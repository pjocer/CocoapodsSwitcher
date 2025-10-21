import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from colorama import Fore
from packaging import version as packaging_version

from pod_switcher.logger import log, warn, error
import pod_switcher.utils as utils
import pod_switcher.constant as constant


BRANCH_HISTORY_LIMIT = 5000


@dataclass
class BranchLineage:
    branch_ref: str
    local_branch: str
    remote: Optional[str]
    commits: List[str]
    target_index: int
    previous_tag: Optional[str]
    previous_commit: Optional[str]
    previous_index: Optional[int]
    newer_tags: List[str]
    target_commit: str
    head_commit: str


@dataclass
class BranchContext:
    original_branch: str
    active_branch: str
    switched: bool = False


class VersionReverter:
    """Handle reverting published pod versions from code repos and spec repos."""

    def __init__(self, parser):
        self.parser = parser
        self.repo_map = parser.repo_map or {}

    # ------------------------------------------------------------------
    def revert(self, targets: Dict[str, str], *, simple: bool = False) -> None:
        success, failed = [], []
        for pod_name, target_version in targets.items():
            try:
                log(f"开始撤回 {pod_name} ({target_version})...", Fore.CYAN)
                if simple:
                    self._revert_single_simple(pod_name, target_version)
                else:
                    self._revert_single(pod_name, target_version)
                success.append(pod_name)
                log(f"{pod_name} 撤回完成。", Fore.GREEN)
            except Exception as exc:  # pragma: no cover - safety
                failed.append(pod_name)
                error(f"{pod_name} 撤回失败：{exc}")
        if success:
            utils.establish_local_pod_index(self.repo_map)
            try:
                with constant.PODSPEC_REPOS_FILE.open("w", encoding="utf-8") as fh:
                    json.dump(self.repo_map, fh, indent=2, ensure_ascii=False)
                    fh.write("\n")
            except Exception as exc:  # pragma: no cover - defensive
                warn(f"更新 podspec 索引缓存失败：{exc}")
        if failed:
            warn(f"撤回失败的 Pod: {', '.join(failed)}")

    # ------------------------------------------------------------------
    def _resolve_repo_context(self, pod_name: str) -> Tuple[dict, Path, dict]:
        info = self.parser.full_analysis.get(pod_name)
        if not info or not info.get("local_path"):
            raise RuntimeError("未在分析结果中找到对应的本地仓库路径。")

        repo_path = Path(info["local_path"]).resolve()
        if not repo_path.exists():
            raise RuntimeError(f"本地仓库不存在：{repo_path}")
        if not self._is_git_repo(repo_path):
            raise RuntimeError(f"路径不是 Git 仓库：{repo_path}")

        repo_config = self._locate_spec_repo_config(pod_name)
        if not repo_config:
            raise RuntimeError("未能定位到所属的 Podspec 仓库配置。")
        return info, repo_path, repo_config

    # ------------------------------------------------------------------
    def _revert_single(self, pod_name: str, target_version: str) -> None:
        info, repo_path, repo_config = self._resolve_repo_context(pod_name)
        if not self._is_worktree_clean(repo_path):
            raise RuntimeError("仓库存在未提交改动，请先处理后再执行撤回。")

        # 确保最新的 tags 信息
        self._run_git(["git", "fetch", "--tags"], repo_path, check=False)

        current_branch = self._run_git(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_path)
        if current_branch == "HEAD":
            raise RuntimeError("当前处于 detached HEAD 状态，无法推送撤回结果。")

        upstream_ref = self._run_git(
            ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
            repo_path,
            check=False,
        )

        commit_to_tags, tag_to_commit = self._collect_tag_map(repo_path)
        target_commit = tag_to_commit.get(target_version)
        if not target_commit:
            raise RuntimeError(f"在仓库中未找到 tag {target_version} 对应的提交，取消撤回。")

        lineage = self._resolve_branch_lineage(
            repo_path,
            target_version,
            target_commit,
            commit_to_tags,
            current_branch,
            upstream_ref,
        )

        branch_context = self._ensure_branch_checkout(repo_path, lineage, current_branch)
        try:
            active_branch = branch_context.active_branch
            active_upstream = self._run_git(
                ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
                repo_path,
                check=False,
            )

            # 重新评估最新分支信息，避免 fetch/checkout 之后发生变化
            lineage = self._resolve_branch_lineage(
                repo_path,
                target_version,
                target_commit,
                commit_to_tags,
                active_branch,
                active_upstream,
            )

            operation_mode = "revert"
            previous_version = lineage.previous_tag
            previous_commit = lineage.previous_commit
            has_newer_release = bool(lineage.newer_tags)
            remote_name = lineage.remote or self._detect_default_remote(repo_path)
            branch_for_push = lineage.local_branch

            if not previous_version or not previous_commit or lineage.previous_index is None:
                warn(f"{target_version} 未找到同分支上的上一版本，无法安全回滚提交，改为仅删除对应 tag。")
                operation_mode = "tag_only"

            head_commit = self._run_git(["git", "rev-parse", "HEAD"], repo_path)
            if operation_mode != "tag_only":
                if not utils.is_descendant_commit(str(repo_path), previous_commit, target_commit):
                    warn(f"{previous_version} 与 {target_version} 不在同一分支谱系上，改为仅删除 tag。")
                    operation_mode = "tag_only"

            if operation_mode != "tag_only":
                if not has_newer_release and head_commit == target_commit:
                    operation_mode = "reset"
                elif head_commit != target_commit and not utils.is_descendant_commit(
                    str(repo_path), target_commit, head_commit
                ):
                    warn(f"当前分支 HEAD 未包含 {target_version}，无法执行撤回，改为仅删除 tag。")
                    operation_mode = "tag_only"

            reset_mode = False
            if operation_mode == "reset":
                self._run_git(["git", "reset", "--hard", previous_commit], repo_path)
                reset_mode = True
            elif operation_mode == "revert":
                commit_slice = lineage.commits[lineage.target_index : lineage.previous_index]
                if not commit_slice:
                    commit_slice = [lineage.target_commit]
                for commit_id in commit_slice:
                    try:
                        self._run_git(["git", "revert", "--no-edit", commit_id], repo_path)
                    except RuntimeError as exc:
                        self._run_git(["git", "revert", "--abort"], repo_path, check=False)
                        raise RuntimeError(f"git revert 失败，请手动处理：{exc}")
            else:
                warn(f"仅删除 {target_version} 对应的 tag，不修改分支提交。")

            self._run_git(["git", "tag", "-d", target_version], repo_path, check=False)
            self._run_git(
                ["git", "push", remote_name, f":refs/tags/{target_version}"],
                repo_path,
                check=False,
            )

            if operation_mode == "reset":
                self._run_git(["git", "push", remote_name, branch_for_push, "--force"], repo_path)
            elif operation_mode == "revert":
                self._run_git(["git", "push", remote_name, branch_for_push], repo_path)

            self._run_git(["git", "push", remote_name, "--tags"], repo_path)
        finally:
            self._restore_branch(repo_path, branch_context)

        self._remove_spec_version(repo_config.get("local_path"), pod_name, target_version, "spec 仓库")
        self._remove_spec_version(
            repo_config.get("local_path_in_cocoapods"),
            pod_name,
            target_version,
            "CocoaPods 镜像仓库",
            allow_push=False,
        )

    def _revert_single_simple(self, pod_name: str, target_version: str) -> None:
        _, repo_path, repo_config = self._resolve_repo_context(pod_name)

        self._run_git(["git", "fetch", "--tags"], repo_path, check=False)
        _, tag_to_commit = self._collect_tag_map(repo_path)
        if target_version not in tag_to_commit:
            raise RuntimeError(f"在仓库中未找到 tag {target_version}，取消撤回。")

        remote_name = self._detect_default_remote(repo_path)
        self._run_git(["git", "tag", "-d", target_version], repo_path, check=False)
        self._run_git(
            ["git", "push", remote_name, f":refs/tags/{target_version}"],
            repo_path,
            check=False,
        )
        self._run_git(["git", "push", remote_name, "--tags"], repo_path)

        self._remove_spec_version(repo_config.get("local_path"), pod_name, target_version, "spec 仓库")
        self._remove_spec_version(
            repo_config.get("local_path_in_cocoapods"),
            pod_name,
            target_version,
            "CocoaPods 镜像仓库",
            allow_push=False,
        )

    # ------------------------------------------------------------------
    def _locate_spec_repo_config(self, pod_name: str) -> Optional[dict]:
        for config in self.repo_map.values():
            local_index = config.get("local_search_index", {})
            coco_index = config.get("cocoapods_search_index", {})
            if pod_name in local_index or pod_name in coco_index:
                return config
        return None

    def _collect_tag_map(self, repo_path: Path) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
        output = self._run_git(["git", "show-ref", "--tags"], repo_path, check=False)
        commit_to_tags: Dict[str, List[str]] = {}
        tag_to_commit: Dict[str, str] = {}
        if not output:
            return commit_to_tags, tag_to_commit
        for line in output.splitlines():
            try:
                commit_hash, ref = line.strip().split()
            except ValueError:
                continue
            if not ref.startswith("refs/tags/"):
                continue
            tag_name = ref.split("refs/tags/", 1)[1]
            commit_to_tags.setdefault(commit_hash, []).append(tag_name)
            tag_to_commit[tag_name] = commit_hash
        return commit_to_tags, tag_to_commit

    @staticmethod
    def _select_version_tag(tags: List[str]) -> str:
        if not tags:
            return ""
        try:
            return max(tags, key=lambda t: packaging_version.parse(t))
        except Exception:
            return sorted(tags)[0]

    def _candidate_branch_refs(
        self,
        repo_path: Path,
        current_branch: str,
        upstream_ref: Optional[str],
    ) -> List[str]:
        refs: List[str] = []
        if current_branch and current_branch != "HEAD":
            refs.append(current_branch)
        if upstream_ref:
            refs.append(upstream_ref)

        remote_refs = self._run_git(
            ["git", "for-each-ref", "--format=%(refname:strip=2)", "refs/remotes"],
            repo_path,
            check=False,
        )
        if remote_refs:
            for ref in remote_refs.splitlines():
                ref = ref.strip()
                if not ref or ref.endswith("/HEAD"):
                    continue
                refs.append(ref)

        seen = set()
        ordered: List[str] = []
        for ref in refs:
            if not ref or ref in seen:
                continue
            seen.add(ref)
            ordered.append(ref)
        return ordered

    def _rev_list_first_parent(self, repo_path: Path, ref: str) -> List[str]:
        output = self._run_git(
            [
                "git",
                "rev-list",
                "--first-parent",
                f"--max-count={BRANCH_HISTORY_LIMIT}",
                ref,
            ],
            repo_path,
            check=False,
        )
        if not output:
            return []
        return output.splitlines()

    def _branch_score(
        self,
        ref: str,
        target_index: int,
        current_branch: str,
        upstream_ref: Optional[str],
    ) -> Tuple[int, int]:
        local_branch = self._extract_remote_branch(ref)[1]
        score = 0
        if upstream_ref and ref == upstream_ref:
            score += 300
        if current_branch and local_branch == current_branch:
            score += 200
        if upstream_ref and upstream_ref.endswith(f"/{local_branch}"):
            score += 100
        return score, -target_index

    def _resolve_branch_lineage(
        self,
        repo_path: Path,
        target_version: str,
        target_commit: str,
        commit_to_tags: Dict[str, List[str]],
        current_branch: str,
        upstream_ref: Optional[str],
    ) -> BranchLineage:
        candidates: List[Tuple[str, List[str], int, Optional[str], Optional[str], Optional[int], List[str]]] = []
        for ref in self._candidate_branch_refs(repo_path, current_branch, upstream_ref):
            commits = self._rev_list_first_parent(repo_path, ref)
            if not commits:
                continue
            try:
                target_index = commits.index(target_commit)
            except ValueError:
                continue
            previous_tag = None
            previous_commit = None
            previous_index: Optional[int] = None
            for index in range(target_index + 1, len(commits)):
                tags = commit_to_tags.get(commits[index], [])
                if tags:
                    previous_tag = self._select_version_tag(tags)
                    previous_commit = commits[index]
                    previous_index = index
                    break
            newer_tags: List[str] = []
            for index in range(0, target_index):
                tags = commit_to_tags.get(commits[index], [])
                if tags:
                    newer_tags.append(self._select_version_tag(tags))
            candidates.append((ref, commits, target_index, previous_tag, previous_commit, previous_index, newer_tags))

        if not candidates:
            raise RuntimeError(f"未能在任何分支中定位到 {target_version} 对应的提交，取消撤回。")

        best = max(
            candidates,
            key=lambda item: self._branch_score(
                item[0],
                item[2],
                current_branch,
                upstream_ref,
            ),
        )
        branch_ref, commits, target_index, previous_tag, previous_commit, previous_index, newer_tags = best
        remote, local_branch = self._extract_remote_branch(branch_ref)
        head_commit = commits[0] if commits else target_commit
        unique_newer = []
        seen_newer = set()
        for tag in newer_tags:
            if tag and tag not in seen_newer:
                seen_newer.add(tag)
                unique_newer.append(tag)
        return BranchLineage(
            branch_ref=branch_ref,
            local_branch=local_branch,
            remote=remote,
            commits=commits,
            target_index=target_index,
            previous_tag=previous_tag,
            previous_commit=previous_commit,
            previous_index=previous_index,
            newer_tags=unique_newer,
            target_commit=target_commit,
            head_commit=head_commit,
        )

    @staticmethod
    def _extract_remote_branch(ref: str) -> Tuple[Optional[str], str]:
        if "/" in ref:
            remote, branch = ref.split("/", 1)
            return remote, branch
        return None, ref

    def _ensure_branch_checkout(
        self,
        repo_path: Path,
        lineage: BranchLineage,
        current_branch: str,
    ) -> BranchContext:
        if lineage.local_branch == current_branch:
            return BranchContext(original_branch=current_branch, active_branch=current_branch, switched=False)

        branch_context = BranchContext(original_branch=current_branch, active_branch=lineage.local_branch, switched=True)
        remote, branch_ref = lineage.remote, lineage.branch_ref
        existing = self._run_git(
            ["git", "show-ref", "--verify", f"refs/heads/{lineage.local_branch}"],
            repo_path,
            check=False,
        )
        if not existing:
            if not remote:
                raise RuntimeError(f"当前分支 {current_branch} 不包含 {branch_ref}，请先手动切换到对应分支。")
            self._run_git(["git", "fetch", remote, lineage.local_branch], repo_path)
            self._run_git(["git", "checkout", "-b", lineage.local_branch, lineage.branch_ref], repo_path)
        else:
            if remote:
                self._run_git(["git", "fetch", remote, lineage.local_branch], repo_path, check=False)
            self._run_git(["git", "checkout", lineage.local_branch], repo_path)
        return branch_context

    def _restore_branch(self, repo_path: Path, context: BranchContext) -> None:
        if context.switched and context.original_branch and context.original_branch != context.active_branch:
            try:
                self._run_git(["git", "checkout", context.original_branch], repo_path)
            except RuntimeError:
                warn(f"切换回原分支 {context.original_branch} 失败，请手动检查。")

    def _detect_default_remote(self, repo_path: Path) -> str:
        output = self._run_git(["git", "remote"], repo_path, check=False)
        if output:
            remotes = [line.strip() for line in output.splitlines() if line.strip()]
            if remotes:
                return remotes[0]
        return "origin"

    # ------------------------------------------------------------------
    def _remove_spec_version(self, repo_path_str: Optional[str], pod_name: str, version: str, label: str, allow_push: bool = True) -> None:
        if not repo_path_str:
            warn(f"未找到 {label} 路径，跳过 {pod_name} {version} 条目清理。")
            return

        repo_path = Path(repo_path_str).expanduser().resolve()
        if not repo_path.exists():
            warn(f"{label} 路径不存在：{repo_path}")
            return
        if not self._is_git_repo(repo_path):
            warn(f"{label} 不是 Git 仓库：{repo_path}")
            return

        if allow_push:
            target_dir = repo_path / pod_name / version
            if not target_dir.exists():
                log(f"{label} 中未找到 {pod_name}/{version}，无需处理。")
                return

            try:
                self._run_git(["git", "pull", "--rebase"], repo_path)
            except RuntimeError as exc:
                warn(f"{label} 仓库拉取失败：{exc}，继续尝试删除本地目录。")

            if not self._is_worktree_clean(repo_path):
                raise RuntimeError(f"{label} 仓库存在未提交的改动，请手动处理后重试。")

            shutil.rmtree(target_dir)
            self._run_git(["git", "add", pod_name], repo_path)
            if not self._repository_has_changes(repo_path):
                warn(f"删除 {pod_name}/{version} 后未检测到改动，可能已经被移除。")
                return

            commit_message = f"chore: remove {pod_name} {version} via pod_switcher."
            self._run_git(["git", "commit", "-m", commit_message], repo_path)
            try:
                self._run_git(["git", "push"], repo_path)
            except RuntimeError as exc:
                warn(f"推送 {label} 仓库失败：{exc}")
        else:
            branch = self._run_git(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_path)
            try:
                self._run_git(["git", "fetch", "origin"], repo_path)
                self._run_git(["git", "reset", "--hard", f"origin/{branch}"], repo_path)
                self._run_git(["git", "clean", "-fd"], repo_path)
            except RuntimeError as exc:
                warn(f"同步 {label} 仓库失败：{exc}")
            residual = repo_path / pod_name / version
            if residual.exists():
                warn(f"{label} 中 {pod_name}/{version} 仍然存在，请手动检查。")

    # ------------------------------------------------------------------
    @staticmethod
    def _run_git(cmd: list, repo_path: Path, check: bool = True) -> str:
        result = subprocess.run(
            cmd,
            cwd=str(repo_path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if check and result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or f"git 命令失败：{' '.join(cmd)}")
        if result.returncode != 0:
            return ""
        return result.stdout.strip()

    @staticmethod
    def _is_git_repo(path: Path) -> bool:
        return (path / ".git").is_dir()

    @staticmethod
    def _is_worktree_clean(path: Path) -> bool:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return status.stdout.strip() == ""

    @staticmethod
    def _repository_has_changes(path: Path) -> bool:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return bool(status.stdout.strip())
