from pathlib import Path
from typing import List, Dict
from pod_switcher.logger import log, error, warn
import shutil, sys, json, json5, time, atexit
from tqdm import tqdm
from colorama import Fore, Style
from copy import deepcopy
import pod_switcher.utils as utils
import pod_switcher.constant as constant
from concurrent.futures import ThreadPoolExecutor, as_completed
from pod_switcher.podfile_lock_parser import PodfileLockParser
from typing import Dict, Optional, Tuple
from packaging.version import parse as parse_version, Version, InvalidVersion

class PodfileParser:

    @atexit.register
    def _close_tqdm_threads():
        try:
            for inst in list(tqdm._instances):
                inst.close()
        except Exception:
            pass

    def __init__(self, args):
        self.args = args
        self.path = Path(args.podfile_path).expanduser().resolve()

        if not self.path.exists():
            error(f"Podfile 不存在: {self.path}")
            sys.exit()

        self.podfile_lock_parser = None
        self.pods: List[Dict] = []
        self.raw_lines = []
        self.repo_map = {}
        self.original_switch_config = {
            "local": [],
            "remote": [],
            "release": []
        }
        self.new_switch_config =  {
            "local": [],
            "remote": [],
            "release": []
        }
        self.full_analysis = {}
        if constant.ORIGINAL_FULL_ANALYSIS_FILE.exists():
            try:
                with open(constant.ORIGINAL_FULL_ANALYSIS_FILE, "r", encoding="utf-8") as f:
                    self.full_analysis = json.load(f)
                    log(f"成功加载 full_analysis 缓存：{constant.ORIGINAL_FULL_ANALYSIS_FILE}")
            except Exception as e:
                warn(f"读取 full_analysis 缓存失败，使用空数据：{e}")

    def _parse_new_switch_config(self):
        with open(self.args.config_path, "r") as f:
            self.new_switch_config = json5.load(f)
        return self.new_switch_config

    def _load_raw_lines(self):
        with open(str(self.path), "r") as f:
            return f.readlines()

    def raw_pod_line(self, name: str) -> str:
        for line in self.raw_lines:
            stripped = line.strip()
            if stripped.startswith("pod ") and f"'{name}'" in stripped or f'"{name}"' in stripped:
                return stripped
        return f"pod '{name}'"
    def parse_pod_info(self):
        """主入口，增加 tqdm 进度显示"""
        start_time = time.time()

        search_result = utils.search_file(self.path.parent, "Podfile.lock")
        self.podfile_lock_path: Path = search_result[0] if search_result else None
        if self.podfile_lock_path:
            log(f"[POD] 开始解析 Podfile.lock: {self.podfile_lock_path}", Fore.GREEN)
            if self.podfile_lock_path.exists():
                self.podfile_lock_parser = PodfileLockParser(self.podfile_lock_path)
            else:
                warn(f"Podfile.lock not found at cached path: {self.podfile_lock_path}")
        else:
            warn("未找到 Podfile.lock，跳过锁文件解析")

        self.raw_lines = self._load_raw_lines()

        log("[POD] 开始解析 Podfile...")
        self._parse()

        self._parse_original_switch_config()
        self._parse_new_switch_config()

        log("[POD] 开始分析所有仓库...")
        self._analyze_all_repos()

        elapsed = time.time() - start_time
        log(f"[POD] parse_pod_info 总耗时 {elapsed:.2f} 秒", Fore.GREEN)

    def _parse(self):
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line.startswith("pod "):
                    continue
                pod_info = self._parse_pod_line(line)
                if pod_info:
                    self.pods.append(pod_info)

    def _parse_pod_line(self, line: str) -> Dict:
        match = constant.POD_LINE_PATTERN.match(line)
        if not match:
            warn(f"未能解析 pod 行: {line}")
            return None

        name = match.group("name")
        params = match.group("params")

        pod_data = {
            "name": name,
            "type": constant.POD_TYPE_RELEASE,  # 默认
            "details": {},
            "raw": line
        }

        if not params:
            # 没有任何额外参数，使用默认远端版本（未指定）
            pod_data["type"] = constant.POD_TYPE_RELEASE
            pod_data["details"] = {}
            warn(f"{name}没有指定release版本")
        elif params.startswith("'") or params.startswith('"'):
            # 明确版本号依赖
            version_match = constant.SIMPLE_VERSION_PATTERN.match(line)
            if version_match:
                pod_data["type"] = constant.POD_TYPE_RELEASE
                pod_data["details"] = {"version": version_match.group("version")}
            else:
                warn(f"版本格式未匹配: {line}")
        else:
            # 可能为 path/git 等键值对形式
            kvs = dict((m.group("key"), m.group("value")) for m in constant.POD_KV_PATTERN.finditer(params))
            if "path" in kvs and len(kvs) == 1:
                pod_data["type"] = constant.POD_TYPE_LOCAL
                pod_data["details"] = {"path": kvs["path"]}
            elif "git" in kvs:
                pod_data["type"] = constant.POD_TYPE_REMOTE
                pod_data["details"] = kvs
            else:
                # 未知或其他复杂情况，统一标为 complex
                pod_data["type"] = constant.POD_TYPE_REMOTE
                pod_data["details"] = kvs

        return pod_data

    def copy_to(self, target_path: Path):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.path, target_path)

    def pod_info(self, name: str):
        return next((d for d in self.pods if d["name"] == name), None)

    def get_pod_priority(self, pod_name: str) -> int:
        """
        从 self.parser.podfile_lock_parser.podfile_lock_analysis 中读取 dependency_priority。
        若缺失，返回一个较大的默认值，确保排在最后。
        """
        lock_map = getattr(self.podfile_lock_parser, "podfile_lock_analysis", {}) or {}
        item = lock_map.get(pod_name) or {}
        # 越小优先级越高；缺省给极大值
        return int(item.get("dependency_priority", 10 ** 9))
    
    def _compare_version_dicts(self, local_index: Optional[Dict[str, str]],
                            coco_index: Optional[Dict[str, str]]) -> Tuple[str, str]:
        """
        比较两个 {version_str: path} 字典，返回 (source, latest_version_str)
        source in {"local", "cocoapods"}
        当某一侧为空则返回另一侧；若都为空则抛异常。
        """
        local_index = local_index or {}
        coco_index = coco_index or {}

        if not local_index and not coco_index:
            raise ValueError("Both local_index and cocoapods_index are empty")

        def _max_version_key(d: Dict[str, str]):
            # 返回版本字符串中最大的（按 parse 比较）
            # 如果 d 为空，返回 None
            if not d:
                return None
            # keys are version strings
            return max(d.keys(), key=lambda s: utils.safe_parse_version(s))

        local_max = _max_version_key(local_index)
        coco_max = _max_version_key(coco_index)

        if local_max and not coco_max:
            return "local", local_max
        if coco_max and not local_max:
            return "cocoapods", coco_max

        # 都存在 -> 比较 parse 后的版本
        parsed_local = utils.safe_parse_version(local_max)
        parsed_coco = utils.safe_parse_version(coco_max)

        if parsed_local >= parsed_coco:
            return "local", local_max
        else:
            return "cocoapods", coco_max

    def search_pod(self, name: str, spec_repo_name=None, local_or_cocoapods_repo=None):
        """
        检索本地已发布 pod 的信息，并对比 local/cocoapods 中哪个版本更新
        返回结构保证与原来一致（或返回 None 并记录错误）
        """
        try:
            # ----- 选择 spec repo -----
            if spec_repo_name in constant.BILI_PODSPEC_REPOS:
                spec_repo = spec_repo_name
            elif "GSO" in name:
                spec_repo = constant.GSO_POD_SPEC_REPO
            else:
                spec_repo = constant.GS_POD_SPEC_REPO

            config = self.repo_map.get(spec_repo)
            if not config:
                raise RuntimeError(f"Invalid pod spec repo {spec_repo}\n\n{self.repo_map}")

            local_index = config.get("local_search_index", {}).get(name)
            cocoapods_index = config.get("cocoapods_search_index", {}).get(name)

            if not local_index and not cocoapods_index:
                raise RuntimeError(f"无法在本地或 cocoapods repo 中找到 {name} 的索引信息")

            # ----- 整合所有版本（去重）并排序（降序） -----
            # 统一把所有 key 转为 str，避免混合类型
            versions_set = {str(v) for v in list(local_index.keys()) + list(cocoapods_index.keys())}
            # 按 parse 后的版本对象排序，保证可比较性
            sorted_versions = sorted(list(versions_set), key=lambda s: utils.safe_parse_version(s), reverse=True)

            # ----- 用户强制选择来源 -----
            if local_or_cocoapods_repo == "local":
                if not local_index:
                    raise RuntimeError("指定来源 local，但本地索引为空")
                latest_version = max(local_index.keys(), key=lambda s: utils.safe_parse_version(s))
                return {
                    "name": name,
                    "source": "local",
                    "spec_repo_name": spec_repo,
                    "latest_version": latest_version,
                    "podspec_path": local_index.get(latest_version),
                    "versions": sorted_versions
                }
            elif local_or_cocoapods_repo == "cocoapods":
                if not cocoapods_index:
                    raise RuntimeError("指定来源 cocoapods，但 cocoapods 索引为空")
                latest_version = max(cocoapods_index.keys(), key=lambda s: utils.safe_parse_version(s))
                return {
                    "name": name,
                    "source": "cocoapods",
                    "spec_repo_name": spec_repo,
                    "latest_version": latest_version,
                    "podspec_path": cocoapods_index.get(latest_version),
                    "versions": sorted_versions
                }

            # ----- 默认比较两侧最大版本 -----
            source, latest_version = self._compare_version_dicts(local_index, cocoapods_index)
            path_map = local_index if source == "local" else cocoapods_index
            podspec_path = path_map.get(latest_version)

            return {
                "name": name,
                "source": source,
                "spec_repo_name": spec_repo,
                "latest_version": latest_version,
                "podspec_path": podspec_path,
                "versions": sorted_versions
            }

        except Exception as e:
            error(f"search_pod failed({name}): {e}")
            return None

    def is_all_simple_version(self) -> bool:
        return all(p["type"] == constant.POD_TYPE_RELEASE for p in self.pods)

    def summary(self):
        log("Podfile 依赖解析结果：")
        for pod in self.pods:
            log(f"  - {pod['name']} ({pod['type']}): {pod['details']}")

    def _parse_original_switch_config(self) -> Dict:
        for pod in self.pods:
            pod_type = pod["type"]
            name = pod["name"]
            details = pod["details"]

            if pod_type == constant.POD_TYPE_LOCAL:
                self.original_switch_config["local"].append({
                    "name": name,
                    "use_local_original_cache": False,
                    "params": details
                })
            elif pod_type == constant.POD_TYPE_REMOTE:
                self.original_switch_config["remote"].append({
                    "name": name,
                    "use_local_original_cache": False,
                    "params": details
                })
            elif pod_type == constant.POD_TYPE_RELEASE:
                version = details.get("version")
                if version:
                    self.original_switch_config["release"].append({
                        "name": name,
                        "use_local_original_cache": False,
                        "version": version
                    })
                else:
                    warn(f"{name} 未指定版本号，跳过加入 release 列表")
            else:
                warn(f"{name} 类型未知或未处理: {pod_type}")

        return self.original_switch_config
    
    def _get_git_info(self, repo_path: Path) -> dict:
        if not (repo_path / ".git").exists():
            return {
                "remote_url": "",
                "local_head": "",
                "local_branch": "",
                "is_clear": True,
                "is_empty": True,
            }

        remote_url = utils.get_git_remote_url(repo_path)
        local_status = constant.GitBranchSyncStatus.LOCAL_IN_SYNC_WITH_REMOTE
        success, is_branch, result = utils.get_git_current_branch_or_commit(repo_path)
        local_head = ""
        local_branch = ""
        if not success:
            is_empty = True

        elif is_branch:
            local_branch = result
            local_status = utils.get_git_sync_status(repo_path=repo_path, remote_branch=f"origin/{local_branch}")
            is_empty = False
        else:
            local_head = result
            is_empty = False

        is_clear = local_status != constant.GitBranchSyncStatus.LOCAL_DIRTY
        return {
            "remote_url": remote_url,
            "local_head": local_head,
            "local_branch": local_branch,
            "is_clear": is_clear,
            "is_empty": is_empty,
            "status": local_status.value
        }

    def _compare_switch_config(self):
        self.original_switch_config
        self.new_switch_config
        return
    
    def is_pod_operable(self, pods=None, type=None):
        if not pods and not type:
            warn("pods和type都没有传入，默认使用config判断是否可操作")
            config_path = Path(self.args.config_path)
            if not config_path.exists():
                warn(f"翻转配置文件不存在：{config_path}")
                return True
            with config_path.open("r", encoding="utf-8") as f:
                config = json5.load(f)
                local = config.get("local", [])
                remote = config.get("remote", [])
                release = config.get("release", [])
            if local and not self.is_pod_operable(pods=[n["name"] for n in local]):
                return False
            if remote and not self.is_pod_operable(pods=[n["name"] for n in remote]):
                return False
            if release and not self.is_pod_operable(pods=[n["name"] for n in release]):
                return False
            return True
        
        pod_names = pods if pods else [item.get("name") for item in self.pods if item.get("type") == type]
        failture_pods = []
        for pod_name in pod_names:
            pod_info = {pod_name: self.full_analysis.get(pod_name)} if self.full_analysis.get(pod_name) else {k: v for k, v in self.full_analysis.items() if v.get("origin_pod_type") == constant.POD_TYPE_LOCAL}
            for name, info in pod_info.items():
                if info.get("is_skipped", False):
                    warn(f"Pod '{pod_name}' was previously skipped, cannot operate.")
                    continue
                pod_local_git_info = info["local_git_info"]
                local_path = info["local_path"]
                if not pod_local_git_info["is_clear"]:
                    failture_pods.append((name, pod_local_git_info, local_path))
                if pod_local_git_info["is_empty"]:
                    failture_pods.append((name, pod_local_git_info, local_path))
        if not failture_pods:
            return True
        else:
            for name, info, path in failture_pods:
                error(f"Pod '{name}' local pod status is not operable: {info['status']}, please check manually: {path}")
            return False


    def _prompt_for_repo_path(self, pod_name: str) -> str:
        """在找不到本地仓库路径时，询问用户手动输入。返回有效路径，或返回 None 表示跳过。"""
        while True:
            tqdm.write(f"Pod '{pod_name}' 未找到本地仓库地址。请输入该 Pod 的本地仓库路径，或输入 'skip' 跳过，'abort' 终止：")
            user_input = input("> ").strip()
            if not user_input:
                tqdm.write("输入为空，请重试。")
                continue
            low = user_input.lower()
            if low in ("skip", "s"):
                # 跳过了该仓库，保存必要信息
                tqdm.write(f"已跳过 Pod '{pod_name}'。")
                pod = self.pod_info(pod_name)
                self.full_analysis[pod_name] = {
                    "local_path": "",
                    "local_git_info": {},
                    "is_skipped": True,
                    "origin_pod_type": pod["type"],
                    "origin_pod_params": deepcopy(pod["details"]),
                    "origin_pod_line_raw": pod["raw"]
                }
                return None
            if low in ("abort", "a"):
                error("用户主动中止。")
                sys.exit(1)
            p = Path(user_input).expanduser().resolve()
            if not p.exists():
                tqdm.write(f"路径无效或不存在：{user_input}，请重试。")
                continue
            return str(p)

    def _resolve_pod_local_path(self, pod_name: str) -> str:
        """返回可用的本地仓库路径；若找不到则调用交互输入。可能返回 None（用户选择跳过）。"""
        cache_pod = self.full_analysis.get(pod_name)
        if cache_pod:
            if cache_pod.get("is_skipped", False):
                # 缓存文件显示之前被跳过了，这里可以添加`取消跳过`的逻辑
                return None
            return cache_pod.get("local_path", "")
        else:
            auto_path = utils.find_local_pod_path(self.args.local_pods_root, pod_name)
            if auto_path:
                return auto_path
            return self._prompt_for_repo_path(pod_name)

    def _analyze_all_repos(self):
        start_time = time.time()
        pod_path_map = {}
        for pod in self.pods:
            pod_name = pod["name"]
            path = self._resolve_pod_local_path(pod_name)
            if path:
                pod_path_map[pod_name] = Path(path).resolve()

        def analyze_single_pod(pod):
            pod_name = pod["name"]
            pod_path = pod_path_map.get(pod_name)
            if not pod_path:
                return None, None
            git_info = self._get_git_info(pod_path)
            return pod_name, {
                "local_path": str(pod_path),
                "local_git_info": git_info,
                "is_skipped": False,
                "origin_pod_type": pod["type"],
                "origin_pod_params": deepcopy(pod["details"]),
                "origin_pod_line_raw": pod["raw"]
            }

        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = []
            with tqdm(total=len(pod_path_map), desc="分析 Pods", ncols=100) as pbar:
                for pod in self.pods:
                    if pod["name"] in pod_path_map:
                        futures.append(executor.submit(analyze_single_pod, pod))
                for future in as_completed(futures):
                    result = future.result()
                    if result and result[0]:
                        self.full_analysis[result[0]] = result[1]
                    pbar.update(1)

        elapsed = time.time() - start_time
        skipped = [name for name, data in self.full_analysis.items() if data.get("is_skipped", False)]
        if skipped:
            warn(f"以下 Pods 已被跳过（缺少本地仓库路径）：{', '.join(skipped)}")


        log(f"[POD] Finished analyzing all repositories in {elapsed:.2f} seconds", Fore.GREEN)
        return self.full_analysis
    
    def analyze_all_podspec_repos(self):
        start_time = time.time()
        try:
            gsospecs_repo_name = utils.ensure_repo_exists(constant.GSO_POD_SPEC_REPO, constant.GSOSPECS_URL)
            gsospecs_local_path = utils.find_local_spec_repo_path(constant.GSOSPECS_URL, self.args.local_pods_root) or ""
            bgsspecs_repo_name = utils.ensure_repo_exists(constant.GS_POD_SPEC_REPO, constant.BGSSPECS_URL)
            bgsspecs_local_path = utils.find_local_spec_repo_path(constant.BGSSPECS_URL, self.args.local_pods_root) or ""
            self.repo_map = {
                constant.GSO_POD_SPEC_REPO: {
                    "real_name": gsospecs_repo_name,
                    "local_path": gsospecs_local_path,
                    "remote_url": constant.GSOSPECS_URL,
                    "folder_name": str(Path(gsospecs_local_path).name),
                    "local_path_in_cocoapods": str(Path.home() / ".cocoapods" / "repos" / gsospecs_repo_name)
                },
                constant.GS_POD_SPEC_REPO: {
                    "real_name": bgsspecs_repo_name,
                    "local_path": bgsspecs_local_path,
                    "remote_url": constant.BGSSPECS_URL,
                    "folder_name": str(Path(bgsspecs_local_path).name),
                    "local_path_in_cocoapods": str(Path.home() / ".cocoapods" / "repos" / bgsspecs_repo_name)
                }
            }
            constant.EXCLUDED_DIRS = [str(Path(gsospecs_local_path).name), str(Path(bgsspecs_local_path).name)]
            utils.update_podspec_repo(self.repo_map)
            utils.establish_local_pod_index(self.repo_map)
            with constant.PODSPEC_REPOS_FILE.open("w", encoding="utf-8") as f:
                json.dump(self.repo_map, f, indent=2, ensure_ascii=False)

            elapsed = time.time() - start_time
            log(f"[POD] Finished analyzing all podspec repositories in {elapsed:.2f} seconds", Fore.GREEN)
        except Exception as e:
            elapsed = time.time() - start_time
            error(f"[POD] Failed analyzing all podspec repositories in {elapsed:.2f} seconds")
            sys.exit()
