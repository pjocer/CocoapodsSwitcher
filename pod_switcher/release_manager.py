import json
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from colorama import Fore, Style
from packaging import version as packaging_version
from tqdm import tqdm

from pod_switcher.logger import log, warn, error
import pod_switcher.constant as constant
import pod_switcher.utils as utils


@dataclass
class ReleaseTask:
    name: str
    info: dict
    priority: int
    release_version: Optional[str] = None
    enforce_version_increment: bool = True
    search_data: Optional[dict] = None
    repo_config: Optional[dict] = None

    def to_payload(self) -> dict:
        return {
            "name": self.name,
            "info": self.info,
            "priority": self.priority,
            "release_version": self.release_version,
            "enforce_version_increment": self.enforce_version_increment,
            "search_data": self.search_data,
            "repo_config": self.repo_config,
        }

    @staticmethod
    def from_payload(payload: dict) -> "ReleaseTask":
        return ReleaseTask(
            name=payload["name"],
            info=payload["info"],
            priority=payload.get("priority", 0),
            release_version=payload.get("release_version"),
            enforce_version_increment=payload.get("enforce_version_increment", True),
            search_data=payload.get("search_data"),
            repo_config=payload.get("repo_config"),
        )


@dataclass
class ReleaseTaskResult:
    name: str
    success: bool
    new_version: str | None = None
    message: str = ""


class InlineProgress:
    """Simple logger that mimics tqdm interface for inline release operations."""

    def __init__(self, pod_name: str):
        self.pod_name = pod_name

    def write(self, message: str):
        if message:
            log(f"[{self.pod_name}] {message}")

    def set_description(self, message: str):
        if message:
            log(f"[{self.pod_name}] {message}")

    def set_postfix_str(self, message: str):
        if message:
            log(f"[{self.pod_name}] {message}")


class ReleaseManager:
    MAX_PARALLEL = 3
    POLL_INTERVAL = 1.0
    WAIT_TIMEOUT = 3600.0

    def __init__(self, args, parser):
        self.args = args
        self.parser = parser
        self.release_versions: Dict[str, str] = getattr(args, "release_versions", {}) or {}
        self.profile = getattr(args, "profile", constant.ACTIVE_PROFILE)
        self.profile_slug = getattr(args, "profile_slug", constant.ACTIVE_PROFILE_SLUG)
        # release_status 目录用于主进程与子终端之间交换状态/载荷文件
        self.status_dir = constant.CACHE_DIR / "release_status"
        self.status_dir.mkdir(parents=True, exist_ok=True)
        self.python_exec = shlex.quote(sys.executable)
        self.project_root = constant.ROOT_DIR.parent

    # Public API ----------------------------------------------------------------

    def publish(self, release_pods: Dict[str, dict], release_all: bool) -> Dict[str, ReleaseTaskResult]:
        tasks = self._prepare_tasks(release_pods)
        if not tasks:
            return {}
        if len(tasks) == 1:
            return self._run_inline(tasks[0], release_all)
        return self._run_parallel(tasks, release_all)

    def run_single_task(self, task: ReleaseTask, *, skip_cache_clean: bool = False) -> ReleaseTaskResult:
        if not skip_cache_clean:
            ReleaseManager._clean_cache_for_tasks([task], release_all=False)
        return ReleaseManager._execute_release(task)

    # Preparation ----------------------------------------------------------------

    def _prepare_tasks(self, release_pods: Dict[str, dict]) -> List[ReleaseTask]:
        tasks: List[ReleaseTask] = []
        for name, info in release_pods.items():
            priority = self.parser.get_pod_priority(name)
            release_version = self.release_versions.get(name)
            search_data = self.parser.search_pod(name)
            if not search_data:
                warn(f"{name} 无法检索当前发布信息，跳过。")
                continue
            spec_repo_name = search_data.get("spec_repo_name")
            repo_config = self.parser.repo_map.get(spec_repo_name)
            if not repo_config:
                warn(f"{name} 未找到 spec repo 配置，跳过。")
                continue
            tasks.append(
                ReleaseTask(
                    name=name,
                    info=info,
                    priority=priority,
                    release_version=release_version,
                    enforce_version_increment=release_version is None,
                    search_data=search_data,
                    repo_config=repo_config,
                )
            )
        tasks.sort(key=lambda t: (t.priority, t.name.lower()))
        return tasks

    # Cache cleaning -------------------------------------------------------------

    @staticmethod
    def _clean_cache_for_tasks(tasks: List[ReleaseTask], release_all: bool):
        if release_all:
            ReleaseManager._run_cache_command(["pod", "cache", "clean", "--all"])
        else:
            for task in tasks:
                ReleaseManager._run_cache_command(["pod", "cache", "clean", task.name, "--all"])

    @staticmethod
    def _run_cache_command(cmd: List[str]):
        try:
            log(f"执行缓存清理命令：{' '.join(cmd)}")
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as exc:
            warn(f"缓存清理命令执行失败：{' '.join(cmd)}（{exc}）")

    # Inline execution -----------------------------------------------------------

    def _run_inline(self, task: ReleaseTask, release_all: bool) -> Dict[str, ReleaseTaskResult]:
        ReleaseManager._clean_cache_for_tasks([task], release_all)
        result = ReleaseManager._execute_release(task)
        if result.success:
            log(f"{task.name} 发布成功：{result.new_version}")
        else:
            warn(f"{task.name} 发布失败：{result.message}")
        return {task.name: result}

    # Parallel execution ---------------------------------------------------------

    def _run_parallel(self, tasks: List[ReleaseTask], release_all: bool) -> Dict[str, ReleaseTaskResult]:
        ReleaseManager._clean_cache_for_tasks(tasks, release_all)
        results: Dict[str, ReleaseTaskResult] = {}
        total = len(tasks)
        with tqdm(total=total, desc="Publishing Pods") as bar:
            index = 0
            while index < len(tasks):
                chunk = tasks[index : index + self.MAX_PARALLEL]
                status_paths: Dict[str, Path] = {}
                payload_paths: Dict[str, Path] = {}
                start_times = {}
                for task in chunk:
                    status_file = self._status_file_path(task.name)
                    if status_file.exists():
                        status_file.unlink()
                    payload_file = status_file.with_suffix(".payload.json")
                    if payload_file.exists():
                        payload_file.unlink()
                    self._write_task_payload(task, payload_file)
                    self._launch_worker(task, status_file, payload_file)
                    status_paths[task.name] = status_file
                    payload_paths[task.name] = payload_file
                    start_times[task.name] = time.time()

                pending = set(status_paths.keys())
                while pending:
                    for pod_name in list(pending):
                        status_file = status_paths[pod_name]
                        if status_file.exists():
                            result = self._read_status_file(pod_name, status_file)
                            results[pod_name] = result
                            if result.success:
                                log(f"{pod_name} 发布成功：{result.new_version}")
                            else:
                                warn(f"{pod_name} 发布失败：{result.message}")
                            try:
                                status_file.unlink()
                            except OSError:
                                pass
                            payload_file = payload_paths.get(pod_name)
                            if payload_file and payload_file.exists():
                                try:
                                    payload_file.unlink()
                                except OSError:
                                    pass
                            pending.remove(pod_name)
                            bar.update(1)
                        else:
                            if time.time() - start_times[pod_name] > self.WAIT_TIMEOUT:
                                warn(f"{pod_name} 发布超时，未收到子进程反馈。")
                                results[pod_name] = ReleaseTaskResult(
                                    name=pod_name,
                                    success=False,
                                    new_version=None,
                                    message="子进程超时未返回结果",
                                )
                                payload_file = payload_paths.get(pod_name)
                                if payload_file and payload_file.exists():
                                    try:
                                        payload_file.unlink()
                                    except OSError:
                                        pass
                                pending.remove(pod_name)
                                bar.update(1)
                    if pending:
                        time.sleep(self.POLL_INTERVAL)
                index += len(chunk)
        return results

    def _write_task_payload(self, task: ReleaseTask, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            json.dump(task.to_payload(), fh, ensure_ascii=False)

    def _launch_worker(self, task: ReleaseTask, status_file: Path, payload_file: Path):
        command_args = [
            self.python_exec,
            "-m",
            "pod_switcher",
        ]

        command_args.extend(["--profile", self.profile])
        if getattr(self.args, "config_path", None):
            command_args.extend(["--config-path", str(self.args.config_path)])

        command_args.extend(
            [
                "release-worker",
                "--pod",
                task.name,
                "--status-file",
                str(status_file),
                "--task-payload",
                str(payload_file),
            ]
        )
        if task.release_version:
            command_args.extend(["--release-version", task.release_version])
        command_args.append("--skip-cache-clean")

        command = " ".join(shlex.quote(arg) for arg in command_args)
        working_dir = shlex.quote(str(self.project_root))
        script = (
            'tell application "Terminal"\n'
            "    activate\n"
            f'    do script "cd {working_dir} && {command}"\n'
            "end tell"
        )
        subprocess.run(["osascript", "-e", script], check=True)

    def _status_file_path(self, pod_name: str) -> Path:
        sanitized = self._sanitize_name(pod_name)
        return self.status_dir / f"{sanitized}.json"

    def _read_status_file(self, pod_name: str, path: Path) -> ReleaseTaskResult:
        try:
            with path.open("r", encoding="utf-8") as f:
                payload = json.load(f)
        except Exception as exc:
            return ReleaseTaskResult(name=pod_name, success=False, message=f"读取状态文件失败: {exc}")

        status = payload.get("status")
        message = payload.get("message", "")
        version = payload.get("version")
        return ReleaseTaskResult(
            name=pod_name,
            success=status == "success",
            new_version=version,
            message=message,
        )

    # Core release ---------------------------------------------------------------

    @staticmethod
    def _execute_release(task: ReleaseTask) -> ReleaseTaskResult:
        progress = InlineProgress(task.name)
        local_path = Path(task.info["local_path"]).resolve()
        search_data = task.search_data or {}
        repo_config = task.repo_config or {}
        relative_podspec = None
        try:
            if not local_path.exists():
                raise RuntimeError(f"本地仓库不存在：{local_path}")

            origin_params = task.info.get("origin_pod_params", {})
            checkout_needed, normalized_params = utils.needs_checkout(str(local_path), origin_params)
            if checkout_needed:
                progress.write("执行仓库 checkout...")
                utils.checkout_git_target(task.name, str(local_path), bar=progress, **normalized_params)
            elif normalized_params.get("branch"):
                branch = normalized_params["branch"]
                progress.write(f"同步分支 {branch}...")
                status = constant.GitBranchSyncStatus(task.info["local_git_info"]["status"])
                if not utils.sync_git(task.name, str(local_path), status=status, branch=branch, bar=progress):
                    raise RuntimeError(f"同步分支 {branch} 失败")

            if not ReleaseManager._is_worktree_clean(local_path):
                raise RuntimeError("工作区存在未提交的改动，请提交或清理后再尝试发布。")

            podspec_path = Path(utils.find_podspec(str(local_path), task.name)).resolve()
            relative_podspec = os.path.relpath(podspec_path, local_path)

            if not search_data:
                raise RuntimeError("无法检索当前已发布版本信息。")
            current_version = search_data["latest_version"]
            versions = search_data.get("versions", [])
            podspec_repo = repo_config
            if not podspec_repo:
                raise RuntimeError("未找到对应的 podspec 仓库配置。")

            target_version = task.release_version or utils.bump_version(current_version)
            enforce_increment = task.enforce_version_increment and not task.release_version
            if enforce_increment and packaging_version.parse(target_version) <= packaging_version.parse(current_version):
                raise RuntimeError(f"目标版本 {target_version} 必须大于当前版本 {current_version}")
            if target_version in versions:
                raise RuntimeError(f"目标版本 {target_version} 已存在，请检查 `--release-version` 设置。")

            if task.release_version is None:
                progress.write("校验当前提交是否包含于最新版本之后...")
                local_commit = ReleaseManager._run_git(["git", "rev-parse", "HEAD"], local_path)
                current_tag_commit = ReleaseManager._run_git(["git", "rev-list", "-n", "1", current_version], local_path)
                if not utils.is_descendant_commit(str(local_path), current_tag_commit, local_commit):
                    raise RuntimeError("当前提交不是最新发布版本的后代，请 rebase 后重试。")

            progress.write(f"更新 {task.name}.podspec 版本至 {target_version}...")
            utils.update_podspec_version(str(podspec_path), target_version)

            commit_branch, committed_version = utils.git_commit_and_tag(
                str(local_path),
                task.name,
                target_version,
                files=[relative_podspec],
            )

            progress.write("执行 pod repo lint/push ...")
            utils.publish_pod(
                str(local_path),
                str(podspec_path),
                podspec_repo["real_name"],
                commit_branch,
                committed_version,
                progress,
            )

            return ReleaseTaskResult(name=task.name, success=True, new_version=committed_version)

        except Exception as exc:
            progress.write(f"{Fore.RED}{exc}{Style.RESET_ALL}")
            return ReleaseTaskResult(name=task.name, success=False, message=str(exc))
        finally:
            try:
                if relative_podspec and not ReleaseManager._is_worktree_clean(local_path):
                    ReleaseManager._run_git(["git", "checkout", "--", relative_podspec], local_path, check=False)
            except Exception:
                pass

    # Utilities ------------------------------------------------------------------

    @staticmethod
    def _run_git(cmd: List[str], repo_path: Path, check: bool = True) -> str:
        result = subprocess.run(
            cmd,
            cwd=str(repo_path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if check and result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "git 命令执行失败")
        if result.returncode != 0:
            return ""
        return result.stdout.strip()

    @staticmethod
    def _is_worktree_clean(repo_path: Path) -> bool:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return status.stdout.strip() == ""

    @staticmethod
    def _sanitize_name(name: str) -> str:
        sanitized = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in name)
        return sanitized.lower()


def run_release_worker(args):
    """Entrypoint for the release-worker sub-command."""
    status_path = Path(args.status_file)
    status_path.parent.mkdir(parents=True, exist_ok=True)

    pod_name = args.pod
    override_version = getattr(args, "release_version", None)
    payload_path = Path(getattr(args, "task_payload", ""))

    try:
        if not payload_path.exists():
            raise RuntimeError(f"任务载荷文件不存在：{payload_path}")
        with payload_path.open("r", encoding="utf-8") as fh:
            payload_data = json.load(fh)
        task = ReleaseTask.from_payload(payload_data)
        if task.name != pod_name:
            warn(f"任务载荷与指定 Pod 不一致（{task.name} != {pod_name}），以载荷数据为准。")
        if override_version:
            task.release_version = override_version
            task.enforce_version_increment = False
        if not getattr(args, "skip_cache_clean", False):
            ReleaseManager._clean_cache_for_tasks([task], release_all=False)
        result = ReleaseManager._execute_release(task)
        payload = {
            "pod": pod_name,
            "status": "success" if result.success else "failed",
            "version": result.new_version,
            "message": result.message,
        }
    except Exception as exc:
        payload = {
            "pod": pod_name,
            "status": "failed",
            "version": None,
            "message": str(exc),
        }
        error(f"[release-worker] {pod_name} 发布失败：{exc}")

    with status_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
