import os, json, subprocess, urllib.parse, requests, sys, tty, termios, re, shutil, time
from pathlib import Path
from colorama import Fore, Style, init
from tqdm import tqdm
from clone_helper.cli import parse_arguments
from clone_helper.logger import log, warn, error

init(autoreset=True)

# Global configuration variables
GITLAB_HOST = "https://git.bilibili.co"
PRIVATE_TOKEN = ""  # to be set from CLI token
DEST_DIR = os.path.expanduser("~/bilibili/LocalPods")  # 目标下载路径
ROOT_GROUP = "game/mfe/gamesdk/ios"  # Group 路径
REPORT_FILE = Path(f"{ROOT_GROUP.replace('/', '_')}_repo_analysis.json")
FLATTEN = False      # 是否平铺克隆所有仓库（不保留 Group 子目录）
FORCE_CLONE = False  # 是否强制克隆（本地存在的仓库也重新克隆）

import requests
from requests.exceptions import SSLError, ConnectionError, Timeout, RequestException, JSONDecodeError

def api_get(url):
    headers = {"PRIVATE-TOKEN": PRIVATE_TOKEN}
    try:
        r = requests.get(url, headers=headers, timeout=15)  # 增加合理超时（秒）

        if not r.ok:
            error(f"请求失败: {url}")
            warn(f"状态码: {r.status_code}")
            warn(f"返回内容: {r.text}")
            sys.exit()

        try:
            return r.json()
        except ValueError as e:  # JSON 解析异常
            warn(f"JSON解析失败: {e}")
            warn(f"原始响应: {r.text[:500]}")  # 截取前500字符以防日志太长
            sys.exit()

    except SSLError as e:
        warn(f"SSL错误: {e}")
        warn("⚠️ 建议检查证书信任或尝试 verify=False 以确认问题来源。")
        sys.exit()
    except ConnectionError as e:
        warn(f"连接错误: {e}")
        warn("⚠️ 请检查网络或代理配置。")
        sys.exit()
    except Timeout:
        warn(f"请求超时: {url}")
        sys.exit()
    except RequestException as e:
        warn(f"请求异常: {e}")
        sys.exit()
    except Exception as e:
        warn(f"未知异常: {type(e).__name__} - {e}")
        sys.exit()


def ensure_dir_exists(path):
    os.makedirs(path, exist_ok=True)

def clean_directory(path: Path):
    try:
        shutil.rmtree(path)
    except Exception as e:
        tqdm.write(Fore.YELLOW + f"清理目录 {path} 失败：{e}" + Style.RESET_ALL)


def check_repo_exist(repo, repo_rel_path, pbar):
    repo_name = repo["name"]
    clone_url = repo["ssh_url_to_repo"]
    repo_path = Path(DEST_DIR) / repo_rel_path

    # If force-clone is enabled, treat every repo as not existing (to force re-clone)
    if FORCE_CLONE:
        if repo_path.exists():
            pbar.write(f"{Fore.MAGENTA}{repo_name}{Style.RESET_ALL} 已存在，将根据 --force-clone 参数重新克隆。")
        else:
            pbar.write(f"{repo_name}仓库不存在，加入待克隆列表...")
        return False

    # Normal existence check (when not forcing):
    if not (repo_path.exists() and (repo_path / ".git").exists()):
        pbar.write(f"{repo_name}仓库不存在，加入待克隆列表...")
        return False
    try:
        # Check if it's a valid Git repository
        result = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3
        )
        if result.returncode != 0 or result.stdout.strip() != "true":
            error_msg = result.stderr.strip() or result.stdout.strip() or "未知错误"
            pbar.write(f"{Fore.RED}本地仓库{repo_path}({clone_url})校验异常，加入待克隆列表，异常原因：{error_msg}")
            return False

        result = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3
        )
        commit_hash = result.stdout.strip()
        if result.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit_hash):
            error_msg = result.stderr.strip() or result.stdout.strip() or "获取 HEAD 提交失败"
            pbar.write(f"{Fore.RED}本地仓库{repo_path}({clone_url})校验异常，加入待克隆列表，异常原因：{error_msg}")
            return False

        # Repo exists and passed basic checks
        pbar.write(f"{Fore.MAGENTA}{repo_name}{Style.RESET_ALL} 已存在，跳过...")
        return True

    except subprocess.TimeoutExpired as e:
        pbar.write(f"{Fore.RED}本地仓库{repo_path}({clone_url})校验超时，加入待克隆列表，异常原因：{str(e)}")
        return False
    except Exception as e:
        pbar.write(f"{Fore.RED}本地仓库{repo_path}({clone_url})校验失败，加入待克隆列表，异常原因：{str(e)}")
        return False

def get_single_char(prompt=""):
    # ... (unchanged) ...
    # Reads a single Y/N char from user input without pressing Enter.
    sys.stderr.write(prompt); sys.stderr.flush()
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    sys.stderr.write("\n")
    return ch.lower()

def collect_all_group_paths(group_path, result):
    result.append(group_path)
    encoded_group = urllib.parse.quote(group_path, safe='')
    page = 1
    while True:
        url = f"{GITLAB_HOST}/api/v4/groups/{encoded_group}/subgroups?per_page=100&page={page}"
        subgroups = api_get(url)
        if not subgroups:
            break
        for sg in subgroups:
            collect_all_group_paths(sg["full_path"], result)
        page += 1

def fetch_repos_from_group_paths(group_paths):
    repo_list = []
    with tqdm(total=len(group_paths), desc=f"正在分析 GitLab Group {ROOT_GROUP}") as pbar:
        for group_path in group_paths:
            encoded_group = urllib.parse.quote(group_path, safe='')
            page = 1
            while True:
                url = f"{GITLAB_HOST}/api/v4/groups/{encoded_group}/projects?per_page=100&page={page}"
                projects = api_get(url)
                if not projects:
                    break
                for repo in projects:
                    if repo.get("empty_repo", False):
                        pbar.write(f"{Fore.YELLOW}跳过空仓库: {repo['name']} {Style.RESET_ALL} (GIT: {repo['http_url_to_repo']})")
                        continue
                    repo_name = repo["name"]
                    clone_url = repo["ssh_url_to_repo"]
                    # Determine local path: flatten vs preserve hierarchy
                    if FLATTEN:
                        repo_rel_path = Path(repo_name)
                    else:
                        repo_rel_path = Path(group_path.replace(ROOT_GROUP, "").strip("/")) / repo_name

                    is_exist = check_repo_exist(repo, repo_rel_path, pbar)
                    repo_list.append({
                        "path": str(Path(DEST_DIR) / repo_rel_path),  # full path string
                        "name": repo_name,
                        "clone_url": clone_url,
                        "is_exist": is_exist
                    })
                if len(projects) < 100:
                    break
                page += 1
            pbar.update(1)
    return repo_list

def clone_repo_inline_progress(name, clone_url, target_path, pbar, index, total, is_shallow_clone):
    pbar.set_description(f"正在克隆 {Fore.MAGENTA}{name}{Style.RESET_ALL} ({index}/{total})")
    pbar.n = 0
    pbar.refresh()

    if target_path.exists():
        clean_directory(target_path)
        
    ensure_dir_exists(target_path)

    # Prepare git clone command
    if is_shallow_clone:
        clone_cmd = ["git", "clone", "--filter=blob:none", "--depth=1", "--progress", clone_url, str(target_path)]
    else:
        clone_cmd = ["git", "clone", "--progress", clone_url, str(target_path)]
    process = subprocess.Popen(
        clone_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        bufsize=1, text=True
    )
    # Live progress parsing
    percentage = 0
    progress_regex = re.compile(r"Receiving objects:\s+(\d+)%")
    for line in process.stderr:
        match = progress_regex.search(line)
        if match:
            new_pct = int(match.group(1))
            if new_pct > percentage:
                pbar.update(new_pct - percentage)
                percentage = new_pct

    process.wait()
    pbar.n = 100
    pbar.refresh()
    return (process.returncode == 0)

def execute_clone_process(host, token, group, dest, auto_clone=False, is_shallow_clone=True,
                          flatten=False, force_clone=False):
    global GITLAB_HOST, PRIVATE_TOKEN, DEST_DIR, ROOT_GROUP, REPORT_FILE, FLATTEN, FORCE_CLONE

    # Set up global configs from arguments
    log(f"Using host: {host.rstrip('/')}")
    GITLAB_HOST = host.rstrip('/')
    log(f"Using token: {token[:4]}...{token[-4:]}")
    PRIVATE_TOKEN = token
    log(f"Using destination path: {dest}")
    DEST_DIR = os.path.expanduser(dest)
    log(f"Using group: {group}")
    ROOT_GROUP = group
    REPORT_FILE = Path(f"clone_helper/group_repo_analysis/{ROOT_GROUP.replace('/', '_')}_repo_analysis.json")
    log(f"Using clone mode: {'shallow clone' if is_shallow_clone else 'default branch clone'}")
    # Set flatten/force flags
    FLATTEN = flatten
    FORCE_CLONE = force_clone
    log(f"Using flatten: {flatten}")
    log(f"Using force clone: {force_clone}")

    # Collect all subgroup paths and fetch all repos
    group_paths = []
    collect_all_group_paths(ROOT_GROUP, group_paths)
    repo_list = fetch_repos_from_group_paths(group_paths)

    # Save analysis report to file
    REPORT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        json.dump(repo_list, f, indent=2, ensure_ascii=False)
    abs_report_path = str(REPORT_FILE.resolve())

    # Determine which repos need cloning
    total = len(repo_list)
    if force_clone:
        pending_repos = repo_list
    else:
        pending_repos = [r for r in repo_list if not r["is_exist"]]
    pending = len(pending_repos)

    log(f"分析完成，报告保存在：{abs_report_path}", Fore.GREEN)
    log(f"共发现 {Fore.RED}{total}{Style.RESET_ALL} 个仓库，其中待克隆 {Fore.RED}{pending}{Style.RESET_ALL} 个 🚀")

    # If auto_clone is disabled, ask user for confirmation
    if not auto_clone:
        choice = get_single_char("是否开始执行克隆？请输入 Y/N：")
        if choice != "y":
            log("已取消克隆任务。")
            return

    # Perform cloning for all pending repos
    if pending > 0:
        start_time = time.time()
        index = 0  # count of successful clones
        def format_duration(seconds):
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            parts = []
            if hours: parts.append(f"{hours}小时")
            if minutes: parts.append(f"{minutes}分钟")
            if seconds or not parts: parts.append(f"{seconds}秒")
            return "".join(parts)

        with tqdm(total=100, desc="Start cloning...") as pbar:
            for i, repo in enumerate(pending_repos, start=1):
                name = repo["name"]
                abs_path = Path(repo["path"])
                ok = clone_repo_inline_progress(name, repo["clone_url"], abs_path, pbar, i, pending, is_shallow_clone)
                if not ok:
                    tqdm.write(Fore.RED + f"{name} cloning failed" + Style.RESET_ALL)
                else:
                    index += 1
                    tqdm.write(f"{name} is ready")
                pbar.reset()

        log("克隆结束...")
        elapsed = int(time.time() - start_time)
        log(f"共 {Fore.GREEN}{pending}{Style.RESET_ALL} 个仓库尝试克隆...\n"
            f"成功 {Fore.GREEN}{index}{Style.RESET_ALL}\n"
            f"失败 {Fore.RED}{pending - index}{Style.RESET_ALL}\n"
            f"耗时 {Fore.GREEN}{format_duration(elapsed)}{Style.RESET_ALL}")
    else:
        # No pending repositories to clone
        log("所有仓库已存在，无需克隆。")

def main():
    args = parse_arguments()
    execute_clone_process(
        host=args.host,
        token=args.token,
        group=args.group,
        dest=args.dest,
        auto_clone=args.auto_clone,
        is_shallow_clone=not args.clone,
        flatten=args.flatten,
        force_clone=args.force_clone
    )

if __name__ == "__main__":
    main()
