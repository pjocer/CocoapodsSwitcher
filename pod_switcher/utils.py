import subprocess
import shlex
import re, os, tqdm
from pathlib import Path
from pod_switcher.logger import log, error, warn
import pod_switcher.constant as constant
from colorama import init, Fore, Style
from rich.console import Console
from rich.text import Text
import difflib
from typing import Optional
from packaging.version import parse as parse_version

init(autoreset=True)

def safe_parse_version(v: str):
    """
    将任意版本字符串解析为 packaging 的可比较对象。
    对无法解析的返回一个很小的占位版本（0.0.0），确保比较稳定。
    """
    try:
        # parse 返回 Version 或 LegacyVersion，都可比较
        return parse_version(str(v))
    except Exception:
        # 返回一个非常小的版本以保证可比较（不会大于任何合法版本）
        return parse_version("0.0.0")

def run_subprocess_command(cwd=None, args=None):
    """
    Run a subprocess command and return its output.
    Raise subprocess.CalledProcessError on failure.

    :param cwd: Working directory (str or Path)
    :param args: List of command arguments
    :return: stdout output (str)
    """
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        text=True
    )
    return result.stdout.strip()

def get_git_sync_status(repo_path: str, remote_branch: str = "origin/HEAD") -> constant.GitBranchSyncStatus:
    try:
        # STEP 1: check for uncommitted changes
        status_output = run_subprocess_command(cwd=repo_path, args=["git", "status", "--porcelain"])
        if status_output:
            return constant.GitBranchSyncStatus.LOCAL_DIRTY

        # STEP 2: get local branch name
        local_branch = run_subprocess_command(cwd=repo_path, args=["git", "rev-parse", "--abbrev-ref", "HEAD"])

        # STEP 3: fetch remote to ensure latest
        run_subprocess_command(cwd=repo_path, args=["git", "fetch", "--all"])

        # STEP 4: compare local and remote commit counts
        compare_output = run_subprocess_command(
            cwd=repo_path,
            args=["git", "rev-list", "--left-right", "--count", f"{local_branch}...origin/{local_branch}"]
        )
        ahead, behind = map(int, compare_output.split())

        if ahead > 0 and behind > 0:
            return constant.GitBranchSyncStatus.LOCAL_DIVERGED_FROM_REMOTE
        elif ahead > 0:
            return constant.GitBranchSyncStatus.LOCAL_AHEAD_OF_REMOTE
        elif behind > 0:
            return constant.GitBranchSyncStatus.LOCAL_BEHIND_REMOTE
        else:
            return constant.GitBranchSyncStatus.LOCAL_IN_SYNC_WITH_REMOTE
    except Exception as e:
        error(f"[GIT]failed to sync remote branch {remote_branch} with {repo_path}: \n{e.stderr.strip()}")
        return constant.GitBranchSyncStatus.FAILED

def sync_git(pod_name: str, repo_path: str, status: constant.GitBranchSyncStatus, branch: str, bar: tqdm = None):
    try:
        if not is_git_on_branch(repo_path, branch):
            raise RuntimeError(f"{pod_name}'s local repository is not on branch '{branch}'")

        if status == constant.GitBranchSyncStatus.LOCAL_BEHIND_REMOTE:
            run_subprocess_command(cwd=repo_path, args=["git", "pull", "--rebase"])

        elif status == constant.GitBranchSyncStatus.LOCAL_DIVERGED_FROM_REMOTE:
            run_subprocess_command(cwd=repo_path, args=["git", "pull", "--rebase"])

        elif status == constant.GitBranchSyncStatus.FAILED:
            raise RuntimeError(f"Failed to get local branch sync status for '{pod_name}'")

        elif status == constant.GitBranchSyncStatus.LOCAL_DIRTY:
            raise RuntimeError(f"Local Git repository for '{pod_name}' has uncommitted changes")

        elif status == constant.GitBranchSyncStatus.LOCAL_AHEAD_OF_REMOTE:
            msg = f"{pod_name} is ahead of the remote branch"
            bar.write(msg) if bar else log(msg)

        elif status == constant.GitBranchSyncStatus.LOCAL_IN_SYNC_WITH_REMOTE:
            msg = f"{pod_name} is already in sync with the remote branch"
            bar.write(msg) if bar else log(msg)

        else:
            raise RuntimeError(f"Unknown Git branch sync status: {status.value}")

        return True

    except Exception as e:
        error_msg = f"[GIT] Failed to sync local repository ({status.value}): {e}"
        bar.write(f"{Fore.RED}[ERROR] {error_msg}{Style.RESET_ALL}") if bar else error(error_msg)
        return False
    
def is_git_on_tag(repo_path, tag):
    try:
        current_tag = run_subprocess_command(cwd=repo_path, args=["git", "describe", "--tags", "--exact-match"])
        return current_tag == tag
    except:
        return False

def is_git_on_branch(repo_path, branch):
    try:
        current_branch = run_subprocess_command(cwd=repo_path, args=["git", "rev-parse", "--abbrev-ref", "HEAD"])
        return current_branch == branch
    except:
        return False

def is_git_on_commit(repo_path, commit):
    try:
        current_commit = run_subprocess_command(cwd=repo_path, args=["git", "rev-parse", "HEAD"])
        return current_commit.startswith(commit)
    except:
        return False

def needs_checkout(repo_path, details):
    normalized = dict(details or {})
    if "tag" not in normalized and "version" in normalized:
        normalized["tag"] = normalized.pop("version")
    else:
        normalized.pop("version", None)

    needs = not (
        (normalized.get("tag") and is_git_on_tag(repo_path, normalized.get("tag"))) or
        (normalized.get("branch") and is_git_on_branch(repo_path, normalized.get("branch"))) or
        (normalized.get("commit") and is_git_on_commit(repo_path, normalized.get("commit")))
    )
    return needs, normalized

def checkout_git_target(pod_name:str, repo_path:str, bar:tqdm, git=None, branch=None, tag=None, commit=None):
    if not (Path(repo_path) / ".git").exists():
        raise RuntimeError(f"[ERROR]Not a git repository!")

    # Reset and clean
    run_subprocess_command(cwd=repo_path, args=["git", "reset", "--hard"])
    run_subprocess_command(cwd=repo_path, args=["git", "clean", "-fd"])

    # Handle shallow clones
    if (Path(repo_path) / ".git" / "shallow").exists():
        bar.write(f"[GIT]{pod_name} Detected shallow clone, fetching full history...")
        run_subprocess_command(cwd=repo_path, args=["git", "fetch", "--unshallow"])

    # Fetch all remote data
    run_subprocess_command(cwd=repo_path, args=["git", "fetch", "origin"])
    run_subprocess_command(cwd=repo_path, args=["git", "fetch", "origin", "+refs/tags/*:refs/tags/*"])
    run_subprocess_command(cwd=repo_path, args=["git", "fetch", "origin", "+refs/heads/*:refs/remotes/origin/*"])

    if branch:
        branch = branch.strip("'\"")
        try:
            run_subprocess_command(cwd=repo_path, args=["git", "rev-parse", "--verify", branch])
            run_subprocess_command(cwd=repo_path, args=["git", "reset", "--hard", f"origin/{branch}"])
        except:
            run_subprocess_command(cwd=repo_path, args=["git", "checkout", "-b", branch, f"origin/{branch}"])
            
    elif tag:
        clean_tag = tag.strip("'\"")
        try:
            run_subprocess_command(cwd=repo_path, args=["git", "checkout", clean_tag])
        except Exception as e:
            run_subprocess_command(cwd=repo_path, args=["git", "checkout", f"tags/{clean_tag}"])

    elif commit:
        commit = commit.strip("'\"")
        try:
            run_subprocess_command(cwd=repo_path, args=["git", "checkout", commit])
        except:
            run_subprocess_command(cwd=repo_path, args=["git", "fetch", "origin", "--depth=100000"])
            run_subprocess_command(cwd=repo_path, args=["git", "checkout", commit])

    else:
        raise RuntimeError("[ERROR]No git target specified (branch/tag/commit)")

def get_git_current_branch(repo_path: str, pbar) -> str:
    try:
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo_path
        ).decode().strip()

        if branch == "HEAD":
            if pbar:
                pbar.write(f"{Fore.YELLOW}当前分支为 HEAD（可能处于 detached HEAD 状态），跳过处理：{repo_path}{Fore.RESET}")
            else:
                warn(f"当前分支为 HEAD（可能处于 detached HEAD 状态），跳过处理：{repo_path}")
            return ""
        return branch

    except subprocess.CalledProcessError as e:
        if pbar:
            pbar.write(f"{Fore.RED}获取当前分支失败：{repo_path}{Fore.RESET}")
        else:
            error(f"获取当前分支失败：{repo_path}")
        return ""

def get_git_current_branch_or_commit(repo_path: str):
    try:
        branch = run_subprocess_command(args=["git", "rev-parse", "--abbrev-ref", "HEAD"],cwd=repo_path)
        if branch != "HEAD":
            return True, True, branch

        commit = run_subprocess_command(args=["git", "rev-parse", "HEAD"], cwd=repo_path)
        return True, False, commit

    except subprocess.CalledProcessError as e:
        return False, False, None
    

def get_git_remote_url(repo_path: str) -> str:
    try:
        return run_subprocess_command(args=["git", "remote", "get-url", "origin"], cwd=repo_path)
    except:
        return None

def format_pod_line(name: str, version: str = None, path: str = None, commit: str = None, git: str = None, branch: str = None, tag: str = None) -> str:
        base = f"pod '{name}'"
        options = []
        if version:
            options.append(f"'{version}'")
        if path:
            options.append(f":path => '{path}'")
        if git:
            options.append(f":git => '{git}'")
        if branch:
            options.append(f":branch => '{branch}'")
        if commit:
            options.append(f":commit => '{commit}'")
        if tag:
            options.append(f":tag => '{tag}'")

        if not options:
            return base

        return f"{base}, " + ", ".join(options)

def diff_files(file_path_a: str, file_path_b: str):
    with open(file_path_a, 'r') as f1, open(file_path_b, 'r') as f2:
        lines1 = f1.readlines()
        lines2 = f2.readlines()

    diff = difflib.ndiff(lines2, lines1)
    console = Console()

    for line in diff:
        if line.startswith('+ '):
            console.print(Text(line.rstrip('\n'), style="green"))
        elif line.startswith('- '):
            console.print(Text(line.rstrip('\n'), style="red"))
        elif line.startswith('? '):
            console.print(Text(line.rstrip('\n'), style="yellow"))
        else:
            continue

def update_podspec_repo(podspec_config: dict, update_all: bool = True):
    """
    依赖结构示例：
    {
      "GSOSpecs": {
        "real_name": "bilibili-game-mfe-gamesdk-ios-gsospecs",
        "local_path": "/Users/jocer/bilibili/LocalPods/GSOSpecs",
        "folder_name": "GSOSpecs",
        "local_path_in_cocoapods": "/Users/jocer/.cocoapods/repos/bilibili-game-mfe-gamesdk-ios-gsospecs"
      },
      ...
    }
    """
    def run_cmd(cmd, cwd=None):
        result = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
        return result.stdout.strip()
    try:
        for name, config in podspec_config.items():
            local_path = Path(config["local_path"])
            if not local_path.exists():
                raise RuntimeError(f"{name}{local_path}不存在")
            real_name = config["real_name"]
            if not real_name:
                raise RuntimeError(f"{name}{real_name}podspec repo未能正确匹配")

            log(f"正在更新本地仓库：[{name}]{real_name} ({local_path})", Fore.GREEN)
            # Step 1: 校验是否为 git 仓库
            if not (local_path / ".git").exists():
                raise RuntimeError(f"{local_path} 不是一个 Git 仓库")

            # Step 2: 获取当前分支
            current_branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=local_path)
            if current_branch != "master":
                raise RuntimeError(f"{name} 当前分支是 {current_branch}，不是 master")

            # Step 3: 拉取最新代码
            run_cmd(["git", "pull"], cwd=local_path)
            
            if update_all:
                # Step 4: 更新 Cocoapods 索引
                log(f"更新 pod spec repo: {real_name}", Fore.GREEN)
                run_cmd(["pod", "repo", "update", real_name])

    except Exception as e:
        error(f"\nupdate podspec repo failed: {e}")

def establish_local_pod_index(podspec_config: dict):
    def search_index(root_dir: Path):
        index = {}
        if not root_dir.exists() or not root_dir.is_dir():
            return index

        for first_level in root_dir.iterdir():
            if not first_level.is_dir():
                continue
            pod_name = first_level.name
            index[pod_name] = {}

            for second_level in first_level.iterdir():
                if not second_level.is_dir():
                    continue
                version = second_level.name
                spec_file = second_level / f"{pod_name}.podspec"

                if spec_file.exists() and spec_file.is_file():
                    index[pod_name][version] = str(spec_file.resolve())

        return index

    try:
        for pod_key, config in podspec_config.items():
            local_path = Path(config["local_path"])
            cocoapods_path = Path(config["local_path_in_cocoapods"])

            local_index = search_index(local_path)
            cocoapods_index = search_index(cocoapods_path)

            config["local_search_index"] = local_index
            config["cocoapods_search_index"] = cocoapods_index

            log(f"[{pod_key}] 索引建立完成，共找到本地索引 {len(local_index)} 项，cocoapods 索引 {len(cocoapods_index)} 项")
    except Exception as e:
        error(f"建立本地 Pod 索引失败: {e}")

def find_local_spec_repo_path(remote: str, root_path: Optional[str] = None) -> Optional[str]:
    """
    递归查找本地路径下，Git remote 与目标 remote 匹配的 Podspec 仓库路径。

    :param remote: 目标 Git 仓库的 remote 地址（如 git@git.xxx.com:repo.git）
    :param root_path: 根目录路径，默认使用 ~/.cocoapods/repos
    :return: 匹配的仓库路径（字符串），未找到返回 None
    """
    if root_path is None:
        root_path = str(Path.home() / ".cocoapods" / "repos")
    root_path = Path(root_path).expanduser().resolve()

    if not root_path.exists():
        return None

    for dirpath, dirnames, filenames in os.walk(root_path):
        dirpath = Path(dirpath)
        if not (dirpath / ".git").is_dir():
            continue
        try:
            result = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=dirpath,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                text=True
            )
            current_remote = result.stdout.strip()
            if current_remote == remote:
                return str(dirpath)
        except subprocess.CalledProcessError:
            continue

    return None
    

def find_local_pod_path(root_path=None, pod_name=None, excluded_dirs=constant.EXCLUDED_DIRS, full_analysis=None):
    if full_analysis:
        cache_pod = full_analysis.get(pod_name)
        if cache_pod.get("is_skipped", False):
            return None
        else: 
            return cache_pod.get("local_path", "")
        
    root = Path(root_path).expanduser().resolve()
    pod_name_lower = pod_name.lower()
    excluded_dirs = set(excluded_dirs or [])

    for subdir in root.rglob("*"):
        if not subdir.is_dir():
            continue

        if any(excluded in subdir.parts for excluded in excluded_dirs):
            continue

        if subdir.name.lower() == pod_name_lower:
            podspec_path = subdir / f"{pod_name}.podspec"
            if podspec_path.exists():
                return str(subdir)
            git_dir = subdir / ".git"
            if git_dir.exists() and git_dir.is_dir():
                try:
                    result = subprocess.run(
                        ["git", "-C", str(subdir), "remote", "-v"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=3
                    )
                    remote_urls = result.stdout.lower()
                    if pod_name_lower+".git" in remote_urls:
                        return str(subdir)
                except subprocess.SubprocessError:
                    continue

    return None

def to_abs(p):
    return str(Path(p).expanduser().resolve()) if p else p

# 用于从 search 输出中提取 pod_source 和当前版本号
def parse_pod_search_output(output: str):
    pod_source = None
    versions = []

    for line in output.splitlines():
        if line.strip().startswith("- Versions:"):
            version_line = line.split("Versions:")[-1].strip()
            version_part, _, source_part = version_line.partition("[")
            raw_versions = [v.strip() for v in version_part.split(",")]
            versions.extend(raw_versions)
            if source_part:
                pod_source = source_part.replace("repo]", "").strip()
    return versions, pod_source

# 比较版本号并返回最大值
def get_latest_version(versions):
    def version_key(v):
        # 忽略非数字后缀的影响
        v = re.sub(r'[^0-9.]', '', v)
        return [int(x) if x.isdigit() else 0 for x in v.split('.') if x]
    return sorted(versions, key=version_key)[-1]

# 递增版本号
def bump_version(version):
    parts = re.split(r'[.-]', version)
    for i in reversed(range(len(parts))):
        if parts[i].isdigit():
            parts[i] = str(int(parts[i]) + 1)
            return '.'.join(parts[:i + 1])
    return version + ".1"  # fallback

# 修改 podspec 中的版本号
def update_podspec_version(podspec_path, new_version):
    content = Path(podspec_path).read_text()
    match = re.search(r'Pod::Spec\.new do \|(\w+)\|', content)
    if not match:
        raise ValueError("podspec 未能匹配到 Pod::Spec.new 定义")
    var_name = match.group(1)
    pattern = rf'({re.escape(var_name)}\.version\s*=\s*)(["\'])(.+?)\2'
    content_new = re.sub(pattern, rf'\g<1>\g<2>{new_version}\g<2>', content)
    Path(podspec_path).write_text(content_new)

# git commit、打 tag、推送
def git_commit_and_tag(repo_path, pod_name, version, files=None):
    repo_path = Path(repo_path).resolve()
    files = files or ["."]

    def run(cmd, check=True):
        result = subprocess.run(
            cmd,
            cwd=str(repo_path),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        if check and result.returncode != 0:
            stderr = result.stderr.strip()
            raise RuntimeError(stderr or f"命令执行失败：{' '.join(cmd)}")
        return result

    def capture(cmd):
        return run(cmd).stdout.strip()

    branch = capture(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    if branch == "HEAD":
        raise RuntimeError("当前处于 detached HEAD 状态，请切换到实际分支后再发布。")

    upstream_check = run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], check=False)
    if upstream_check.returncode != 0:
        run(["git", "push", "--set-upstream", "origin", branch])

    for path in files:
        run(["git", "add", path])

    staged_state = run(["git", "diff", "--cached", "--quiet"], check=False)
    if staged_state.returncode == 0:
        raise RuntimeError("未检测到需要提交的改动，请确认 podspec 已更新。")

    commit_message = f"chore: release {pod_name} {version} via pod_switcher."
    run(["git", "commit", "-m", commit_message])

    tag_exists = run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{version}"], check=False)
    if tag_exists.returncode == 0:
        raise RuntimeError(f"Git tag {version} 已存在，请选择新的版本号。")

    run(["git", "tag", version])
    run(["git", "push", "origin", branch])
    run(["git", "push", "origin", version])
    return branch, version
 
# 清理Publish遗留
def fallback_branch_tag(repo_path, branch, tag):
    def run_git_cmd(args, cwd):
        return subprocess.run(["git"] + args, cwd=cwd, check=True, text=True)
    
    try:
        if "_by_pod_switcher" in branch:
            run_git_cmd(["branch", "-D", branch], cwd=repo_path)
            run_git_cmd(["push", "origin", "--delete", branch], cwd=repo_path)
        else:
            run_git_cmd(["reset", "--hard", "HEAD~1"], cwd=repo_path)
            run_git_cmd(["push", "origin", branch, "--force"], cwd=repo_path)

        run_git_cmd(["tag", "-d", tag], cwd=repo_path)
        run_git_cmd(["push", "origin", f":refs/tags/{tag}"], cwd=repo_path)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Fallback commmit failed:{e}")

def publish_pod(repo_path, podspec_path, pod_source, branch, version, bar):

    def run_with_fallback(command, cwd, step_name, path, branch, version, bar):
        if isinstance(command, str):
            command = shlex.split(command)
        try:
            subprocess.run(command, cwd=cwd, check=True)
        except subprocess.CalledProcessError:
            custom_cmd = input(f"{step_name} 失败：{' '.join(command)}\n请输入你想手动执行的完整命令（{Fore.RED}或直接回车退出，不要使用其它方式退出{Style.RESET_ALL}）：\n> ").strip()
            if not custom_cmd:
                bar.write(f"{Fore.RED}取消重试, fallback commit...{Style.RESET_ALL}")
                fallback_branch_tag(path, branch, version)
                raise RuntimeError(f"{step_name} 失败，用户放弃手动重试")
            try:
                parsed_cmd = shlex.split(custom_cmd)
            except ValueError as parse_error:
                bar.write(f"{Fore.RED}解析命令失败：{parse_error}{Style.RESET_ALL}")
                fallback_branch_tag(path, branch, version)
                raise RuntimeError(f"{step_name} 失败，用户输入命令无法解析")

            run_with_fallback(parsed_cmd, cwd, step_name, path, branch, version, bar)

    run_with_fallback(
        ["pod", "repo", "lint", podspec_path, "--verbose"],
        cwd=repo_path,
        step_name="pod repo lint",
        path=repo_path,
        branch=branch,
        version=version,
        bar = bar
    )
    
    run_with_fallback(
        ["pod", "repo", "push", pod_source, podspec_path, "--allow-warnings", "--skip-import-validation", "--use-libraries", f"--sources={constant.BGSSPECS_URL},{constant.GSOSPECS_URL}", "--verbose"],
        cwd=repo_path,
        step_name="pod repo push",
        path=repo_path,
        branch=branch,
        version=version,
        bar = bar
    )

# 查找 .podspec 文件
def find_podspec(repo_path, pod_name):
    podspec_exact = Path(repo_path) / f"{pod_name}.podspec"
    if podspec_exact.exists():
        return str(podspec_exact)

    # fallback: 找任意 podspec
    for root, _, files in os.walk(repo_path):
        for file in files:
            if file.endswith(".podspec"):
                return os.path.join(root, file)
    raise FileNotFoundError(f"No .podspec found for {pod_name}")

def is_descendant_commit(repo_path: str, base_commit: str, target_commit: str) -> bool:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", base_commit, target_commit],
        cwd=repo_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE
    )

    if result.returncode == 0:
        return True
    elif result.returncode == 1:
        return False
    else:
        raise subprocess.CalledProcessError(
            result.returncode,
            result.args,
            output=result.stdout,
            stderr=result.stderr
        )

    
def get_local_repo_url_map():
    output = subprocess.check_output(["pod", "repo", "list"], text=True)
    repo_map = {}
    current_repo = None

    for line in output.splitlines():
        line = line.strip()
        if line and not line.startswith("- "):
            current_repo = line
        elif line.startswith("- URL:") and current_repo:
            url = line.split("URL:")[1].strip()
            repo_map[current_repo] = url
            current_repo = None  # reset for next repo
    return repo_map


def get_repo_name_by_url(target_url: str) -> str:
    try:
        result = subprocess.run(["pod", "repo", "list"], capture_output=True, text=True, check=True)
        lines = result.stdout.splitlines()
        current_repo = None
        for line in lines:
            line = line.strip()
            if line and not line.startswith("-") and not line.startswith("Type:"):
                current_repo = line
            elif "URL:" in line and target_url in line and current_repo:
                log(f"匹配到 repo：{current_repo} 对应 URL：{target_url}")
                return current_repo
        raise RuntimeError(f"未找到{target_url}对应的仓库名称")
    except Exception as e:
        error(f"执行 pod repo list 失败: {e}")
        raise e

def ensure_repo_exists(name_hint: str, git_url: str) -> str:
    repo_name = get_repo_name_by_url(git_url)
    if repo_name:
        return repo_name
    try:
        log(f"未找到 URL：{git_url} 的本地 repo，正在添加...")
        subprocess.run(["pod", "repo", "add", name_hint, git_url], check=True)
        return name_hint
    except Exception as e:
        error(f"添加 pod repo {name_hint} 失败: {e}")
        raise e
    
def parse_safe_version(v: str):
    """
    将版本字符串解析为可比较的对象，如果失败则原样返回，确保能排序
    """
    try:
        return parse_version(v)
    except Exception:
        return v  # 保底
    
def search_file(root: Path, filename: str) -> Optional[list[Path]]:
    """
    在指定目录下递归查找文件（不区分大小写）
    :param root: 根目录
    :param filename: 文件名
    :return: Path 对象列表（绝对路径）
    """
    filename_lower = filename.lower()
    matches = [
        p.resolve()
        for p in root.rglob("*")
        if p.is_file() and p.name.lower() == filename_lower
    ]
    return matches or None
