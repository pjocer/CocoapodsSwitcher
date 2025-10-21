import json5, json
from tqdm import tqdm
from typing import Dict
from pathlib import Path
from colorama import init, Fore, Style
from pod_switcher.logger import log, warn, error
import pod_switcher.utils as utils
from pod_switcher.podfile_parser import PodfileParser
import subprocess
import pod_switcher.constant as constant
from pod_switcher.release_manager import ReleaseManager, ReleaseTaskResult

init(autoreset=True)

class ChangeMapParser:
    def __init__(self, args, parser: PodfileParser):
        self.args = args
        self.config_path = args.config_path
        self.parser = parser
        self.local_pods_root = args.local_pods_root
        self.local, self.remote, self.release = self._load_config()

    def _load_config(self):
        with open(self.config_path, "r") as f:
            config = json5.load(f)
        return (
            config.get("local", []),
            config.get("remote", []),
            config.get("release", [])
        )


    def clear_loaded_config(self):
        self.local = []
        self.remote = []
        self.release = []

    def _update_switch_config_after_adjust_pods(self):
        local, remote, release = self._load_config()
        def dedup_by_name(items):
            seen = set()
            result = []
            for item in items:
                name = item.get("name")
                if name and name not in seen:
                    seen.add(name)
                    result.append(item)
            return result
        
        def remove_by_names(items, names_to_remove):
            return [item for item in items if item.get("name") not in names_to_remove]
        
        # 处理 local
        if self.local:
            local = dedup_by_name(local + self.local)
            new_names = {item["name"] for item in self.local if "name" in item}
            remote = remove_by_names(remote, new_names)
            release = remove_by_names(release, new_names)

        # 处理 remote
        if self.remote:
            remote = dedup_by_name(remote + self.remote)
            new_names = {item["name"] for item in self.remote if "name" in item}
            local = remove_by_names(local, new_names)
            release = remove_by_names(release, new_names)

        # 处理 release
        if self.release:
            release = dedup_by_name(release + self.release)
            new_names = {item["name"] for item in self.release if "name" in item}
            local = remove_by_names(local, new_names)
            remote = remove_by_names(remote, new_names)

        result = {
            "local": local,
            "remote": remote,
            "release": release,
        }

        config_path = Path(self.config_path)
        with config_path.open("w", encoding="utf-8") as f:
            f.write(constant.SWITCH_INTRODUCE.strip() + "\n")
            json.dump(result, f, indent=2, ensure_ascii=False)
            f.write("\n")

    def _get_config(self, config_list, name):
        return next((r for r in config_list if r.get("name") == name), None)

    def _collect_release_candidates(self, target_names=None, release_all: bool = False) -> Dict[str, dict]:
        target_set = set(target_names) if target_names else None
        release_pods: Dict[str, dict] = {}

        for name, info in self.parser.full_analysis.items():
            origin_type = info.get("origin_pod_type")
            if target_set is not None and name not in target_set:
                continue

            if origin_type == constant.POD_TYPE_REMOTE:
                release_pods[name] = info
            elif origin_type == constant.POD_TYPE_RELEASE:
                log(f"{name} 已是 `{constant.POD_TYPE_RELEASE}` 依赖({info['origin_pod_params'].get('version')}), 跳过...")
            elif origin_type == constant.POD_TYPE_LOCAL:
                warn(f"{name} 属于 `{constant.POD_TYPE_LOCAL}` 依赖，发布前请先使用 `--remoteize` 转为远端依赖，跳过...")
            else:
                error(f"{name} 未知的依赖类型 `{origin_type or 'Null'}`，跳过...")

        if target_set:
            missing = target_set - set(release_pods.keys())
            for pod in missing:
                if not self.parser.full_analysis.get(pod):
                    warn(f"{pod} 未在当前 Podfile 分析结果中找到，跳过发布。")
        elif release_all and not release_pods:
            log("未找到需要发布的远端依赖。")

        return release_pods

    def _process_release_success(self, success_map: Dict[str, ReleaseTaskResult], release_pods: Dict[str, dict]):
        if not success_map:
            return

        utils.establish_local_pod_index(self.parser.repo_map)
        with constant.PODSPEC_REPOS_FILE.open("w", encoding="utf-8") as f:
            json.dump(self.parser.repo_map, f, indent=2, ensure_ascii=False)

        for name, result in success_map.items():
            version = result.new_version
            if not version:
                continue
            info = release_pods.get(name, {})
            info.setdefault("origin_pod_params", {})["version"] = version
            self.parser.full_analysis[name]["origin_pod_params"]["version"] = version
            self.parser.full_analysis[name]["origin_pod_type"] = constant.POD_TYPE_RELEASE
            self.release.append({
                "name": name,
                "use_local_original_cache": False,
                "version": version
            })

    def compare_pods_to_update(self):
        log("解析工作 Podfile...")
        result = []
        for pod in self.parser.pods:
            name, pod_type, details = pod["name"], pod["type"], pod["details"]

            should_be_local = name in [r["name"] for r in self.local]
            should_be_remote = name in [r["name"] for r in self.remote]
            should_be_release = name in [r["name"] for r in self.release]

            if should_be_local and pod_type != constant.POD_TYPE_LOCAL:
                warn(f"{name} 本地依赖配置不符，需要更新")
                pod["type"] = constant.POD_TYPE_LOCAL
                result.append(pod)
            elif should_be_remote:
                remote_cfg = self._get_config(self.remote, name)
                if not remote_cfg:
                    warn(f"{name} 未找到 remote 配置，跳过...")
                    continue
                if not self._remote_matches(remote_cfg, pod):
                    warn(f"{name} 复杂依赖配置不符，需要更新")
                    pod["type"] = constant.POD_TYPE_REMOTE
                    result.append(pod)
            elif should_be_release:
                release_cfg = self._get_config(self.release, name)
                if not release_cfg:
                    warn(f"{name} 未找到 release 配置，跳过...")
                    continue
                use_local = release_cfg.get("use_local_original_cache") if release_cfg else False
                if use_local:
                    pod["type"] = constant.POD_TYPE_RELEASE
                    result.append(pod)
                else:
                    desired_version = release_cfg.get("version") if release_cfg else None
                    if desired_version != details.get("version"):
                        pod["type"] = constant.POD_TYPE_RELEASE
                        result.append(pod)
        return result

    def _remote_matches(self, remote_cfg, pod):
        use_local = remote_cfg.get("use_local_original_cache") if remote_cfg else False
        params = remote_cfg.get("params", {})
        pod_name = pod["name"]
        if use_local:
            repo_path = utils.find_local_pod_path(pod_name=pod_name, full_analysis=self.parser.full_analysis)
            if not repo_path:
                if self.parser.full_analysis.get(pod_name).get("is_skipped", False):
                    warn(f"{pod_name}的本地仓库被标记为跳过，切换失败...")
                else:
                    error(f"{pod_name}的本地仓库未找到，切换失败...")
                return False
            params["git"] = utils.get_git_remote_url(repo_path)
            succes, is_branch, git_ref = utils.get_git_current_branch_or_commit(repo_path)
            if not succes:
                error(f"{pod_name}获取本地仓库的提交信息失败")
            elif is_branch:
                params["branch"] = git_ref
            else:
                warn(f"{pod_name}当前为 detached HEAD 状态，使用 commit: {git_ref}（路径：{repo_path}）")
                params["commit"] = git_ref

        for key in ["git", "commit", "branch", "tag", "version"]:
            if key in params and params[key] != pod["details"].get(key):
                return False
        return True

    def adjust_pods(self, pods_to_update):
        result = {}
        bar = tqdm(pods_to_update, desc="处理 Pod", ncols=100)
        for pod in bar:
            name, new_type, details = pod["name"], pod["type"], pod["details"]
            bar.set_description(f"处理 {name}")
            origin = self.parser.pod_info(name)
            if new_type == constant.POD_TYPE_LOCAL:
                result[name] = self._handle_local(bar, name, details, self.parser.full_analysis)
            elif new_type == constant.POD_TYPE_RELEASE:
                result[name] = self._handle_version(bar, name, origin)
            elif new_type == constant.POD_TYPE_REMOTE:
                result[name] = self._handle_complex(bar, name, self.parser.full_analysis)
            else:
                bar.write(Fore.RED + f"{name} 未知类型 {new_type}" + Style.RESET_ALL)

        return {k: v for k, v in result.items() if v is not None}

    def _handle_local(self, bar, name, details, full_analysis):
        repo_path = utils.find_local_pod_path(pod_name=name, full_analysis=full_analysis)
        if not repo_path:
            if self.parser.full_analysis.get(name).get("is_skipped", False):
                bar.write(f"{Fore.YELLOW}{name}的本地仓库被标记为跳过，切换失败...{Style.RESET_ALL}")
            else:
                bar.write(f"{Fore.RED}{name}的本地仓库未找到，切换失败...{Style.RESET_ALL}")
            return False
        
        status:constant.GitBranchSyncStatus = constant.GitBranchSyncStatus(full_analysis[name]["local_git_info"]["status"])

        needs_checkout, normalized_details = utils.needs_checkout(repo_path, details)
        if needs_checkout:
            bar.write(Fore.YELLOW + f"{name} local git info not matched with {normalized_details}, checkout..." + Style.RESET_ALL)
            try:
                utils.checkout_git_target(name, repo_path, bar, **normalized_details)
                bar.write(f"{Fore.GREEN}{name} localization complete.{Style.RESET_ALL}")
                return utils.format_pod_line(name=name, path=repo_path)
            except Exception as e:
                bar.write(Fore.RED + f"[GIT]{str(e)}\n{name} checkout failed, skipping..." + Style.RESET_ALL)
                return None

        elif normalized_details.get("branch"):
            branch = normalized_details["branch"]
            bar.write(f"{Fore.YELLOW}{name}({status.value}) already in {branch}, sync git commit from remote if needed...{Style.RESET_ALL}")
            if utils.sync_git(pod_name=name, repo_path=repo_path, status=status, branch=branch, bar=bar):
                bar.write(f"{Fore.GREEN}{name} localization complete.{Style.RESET_ALL}")
                return utils.format_pod_line(name=name, path=repo_path)
            else:
                bar.write(f"{Fore.RED}{name} localization failed.{Style.RESET_ALL}")
                return None
        else:
            bar.write(f"{Fore.GREEN}{name}({status.value}) localization complete.{Style.RESET_ALL}")
            return utils.format_pod_line(name=name, path=repo_path)

    def _handle_version(self, bar, name, origin):
        release_cfg = self._get_config(self.release, name)
        release_cfg_v = release_cfg.get("version")
        version = origin["details"].get("version")
        if release_cfg_v:
            version = release_cfg_v
        if not version:
            bar.write(f"{Fore.RED} 未找到 {name} 适合的已发布版本，跳过...")
            return None

        try:
            pod_repo_config = self.parser.search_pod(name=name)
            if version not in pod_repo_config["versions"]:
                bar.write(Fore.YELLOW + f"{name} 从本地和远端都未找到这个版本：{version}，该版本可能已被移除，保留替换尝试pod install，若pod install失败请手动检查版本是否已被发布，否则说明本地保留有对应版本的缓存" + Style.RESET_ALL)
                return utils.format_pod_line(name=name, version=version)
        except subprocess.CalledProcessError as e:
            bar.write(Fore.RED + f"pod search {name} 失败: {e.output.decode()}" + Style.RESET_ALL)
            return None

        return utils.format_pod_line(name=name, version=version)

    def _handle_complex(self, bar, name, full_analysis):
        remote_cfg = self._get_config(self.remote, name)
        use_local = remote_cfg.get("use_local_original_cache") if remote_cfg else False
        repo_path = utils.find_local_pod_path(pod_name=name, full_analysis=full_analysis)
        if not repo_path:
            if full_analysis.get(name).get("is_skipped", False):
                bar.write(f"{Fore.YELLOW}{name}的本地仓库被标记为跳过，切换失败...{Style.RESET_ALL}")
            else:
                bar.write(f"{Fore.RED}{name}的本地仓库未找到，切换失败...{Style.RESET_ALL}")
            return None

        success, is_branch, git_ref = utils.get_git_current_branch_or_commit(repo_path)
        if use_local:
            try:
                url = utils.get_git_remote_url(repo_path)
                if not success:
                    bar.write(f"{Fore.RED}{name}获取本地仓库的提交信息失败{Style.RESET_ALL}")
                elif is_branch:
                    return utils.format_pod_line(name=name, git=url, branch=git_ref)
                else:
                    return utils.format_pod_line(name=name, git=url, commit=git_ref)
            except Exception as e:
                bar.write(Fore.RED + f"{name} 获取本地仓库 Git 信息失败: {e}" + Style.RESET_ALL)
                return None

        params = remote_cfg.get("params", {}) if remote_cfg else {}
        tag = params.pop("version", None) or params.pop("tag", None)
        branch = None
        commit = None
        if not success:
            bar.write(f"{Fore.RED}{name}获取本地仓库的提交信息失败{Style.RESET_ALL}")
        elif is_branch:
            branch = params.get("branch") or git_ref
        else:
            message = f"{name}当前为 detached HEAD 状态，使用 commit: {git_ref}（路径：{repo_path}）"
            bar.write(f"{Fore.YELLOW}{message}{Fore.RESET}")
            commit = params.get("commit") or git_ref

        git_url = params.get("git") or utils.get_git_remote_url(repo_path)
        
        if tag:
            return utils.format_pod_line(name=name, git=git_url, tag=tag)
        elif commit:
            return utils.format_pod_line(name=name, git=git_url, commit=commit)
        elif branch:
            return utils.format_pod_line(name=name, git=git_url, branch=branch)

        return utils.format_pod_line(name=name, git=git_url)

    def _adjust_pods(self, pods_to_update):
        if not pods_to_update:
            log( "无需更新的Pod", Fore.GREEN)
            return None
        log("检索到需要更新的pod列表:\n" + Fore.GREEN + json5.dumps(pods_to_update, indent=2, ensure_ascii=False) + Style.RESET_ALL)
        log("解析翻转配置 ...")
        result = self.adjust_pods(pods_to_update)
        self._update_switch_config_after_adjust_pods()
        log(f"Pod 依赖地图生成完成: {self.config_path}", Fore.GREEN)
        return result

    def generate_change_map(self):
        pods_to_update = self.compare_pods_to_update()
        result = self._adjust_pods(pods_to_update)
        return result
    
    def generate_change_map_localize(self, pods):
        """
        将指定的 remote/release pods 转为 local pods
        """
        self.clear_loaded_config()
        for k,v in self.parser.full_analysis.items():
            if k in pods:
                if v["origin_pod_type"] == constant.POD_TYPE_LOCAL:
                    log(f"{k} is already `{constant.POD_TYPE_LOCAL}` pod({v['origin_pod_line_raw']}), skipping....")
                    continue
                data = {
                    "name": k,
                    "use_local_original_cache": False,
                    "params": v["origin_pod_params"]
                }
                self.local.append(data)
        pods_to_update = self.compare_pods_to_update()
        result = self._adjust_pods(pods_to_update)
        return result

    def generate_change_map_localize_all(self):
        """
        将当前 `--podfile-path` 中所有的 remote pods 转为 local pods
        """
        self.clear_loaded_config()
        for k,v in self.parser.full_analysis.items():
            if v["origin_pod_type"] == constant.POD_TYPE_REMOTE:
                data = {
                    "name": k,
                    "use_local_original_cache": False,
                    "params": v["origin_pod_params"]
                }
                self.local.append(data)
            elif v["origin_pod_type"] == constant.POD_TYPE_RELEASE:
                data = {
                    "name": k,
                    "use_local_original_cache": False,
                    "params": v["origin_pod_params"]
                }
                self.local.append(data)
            elif v["origin_pod_type"] == constant.POD_TYPE_LOCAL:
                log(f"{k} is already `{constant.POD_TYPE_LOCAL}` pod({v['origin_pod_line_raw']}), skipping...")
                continue
            else:
                error(f"Unknown pod type `{v.get('origin_pod_type') or 'Null'}`, skipping...")
        pods_to_update = self.compare_pods_to_update()
        result = self._adjust_pods(pods_to_update)
        return result
    
    def generate_change_map_remoteize(self, pods):
        """
        将指定的 local/release pods 转为 remote pods
        默认使用该 Pod 当前所处的 branch/tag
        """
        self.clear_loaded_config()
        for k,v in self.parser.full_analysis.items():
            if k in pods:
                if v["origin_pod_type"] == constant.POD_TYPE_REMOTE:
                    log(f"{k} is already `{constant.POD_TYPE_REMOTE}` pod({v['origin_pod_line_raw']}), skipping....")
                    continue
                elif v["origin_pod_type"] == constant.POD_TYPE_LOCAL:
                    data = {
                        "name": k,
                        "use_local_original_cache": False,
                        "params": {
                            "git": v["local_git_info"]["remote_url"],
                            "branch": v["local_git_info"]["local_branch"],
                            "commit": v["local_git_info"]["local_head"]
                        }
                    }
                    self.remote.append(data)
                elif v["origin_pod_type"] == constant.POD_TYPE_RELEASE:
                    data = {
                        "name": k,
                        "use_local_original_cache": False,
                        "params": {
                            "git": v["local_git_info"]["remote_url"],
                            "tag": v["origin_pod_params"]["version"]
                        }
                    }
                    self.remote.append(data)
                else:
                    error(f"Unknown pod type `{v.get('origin_pod_type') or 'Null'}`, skipping...")

        pods_to_update = self.compare_pods_to_update()
        result = self._adjust_pods(pods_to_update)
        return result  

    def generate_change_map_remoteize_all(self):
        """
        将当前 `--podfile-path` 中所有的 local pods 转为 remote pods
        默认使用 Pod 当前所处的 branch/commit
        """
        self.clear_loaded_config()
        for k,v in self.parser.full_analysis.items():
            if v["origin_pod_type"] == constant.POD_TYPE_LOCAL:
                data = {
                    "name": k,
                    "use_local_original_cache": False,
                    "params": {
                        "git": v["local_git_info"]["remote_url"],
                        "branch": v["local_git_info"]["local_branch"],
                        "commit": v["local_git_info"]["local_head"]
                    }
                }
                self.remote.append(data)
            elif v["origin_pod_type"] == constant.POD_TYPE_REMOTE:
                log(f"{k} is already `{constant.POD_TYPE_REMOTE}` pod({v['origin_pod_line_raw']}), skipping....")
                continue
            elif v["origin_pod_type"] == constant.POD_TYPE_RELEASE:
                warn(f"{k}'s pod type is `{constant.POD_TYPE_RELEASE}`, `--remoteize-all` command will only remoteize the dependencies that are specified as `{constant.POD_TYPE_LOCAL}`, skipping...")
                continue
            else:
                error(f"Unknown pod type `{v.get('origin_pod_type') or 'Null'}`, skipping...")
        pods_to_update = self.compare_pods_to_update()
        result = self._adjust_pods(pods_to_update)
        return result      
    
    def generate_change_map_release(self, pods):
        """
        将指定 remote pods 进行发布, 并翻转为 release pods
        只能对 remote pods 进行发布, e.g. PodA :git => 'xxx', :branch: 'xxx'
        local pods 请先完成提交操作推送到远端，并使用`--remoteize`转为 remote pods
        默认自动递增当前version
        """
        self.clear_loaded_config()
        release_pods = self._collect_release_candidates(pods, release_all=False)
        if not release_pods:
            log(f"No releasable pods found in {pods}...")
            return
        manager = ReleaseManager(self.args, self.parser)
        published_results = manager.publish(release_pods, release_all=False)
        success_map = {name: res for name, res in published_results.items() if res.success and res.new_version}
        if not success_map:
            warn("未成功发布任何 Pod。")
            return
        self._process_release_success(success_map, release_pods)
        pods_to_update = self.compare_pods_to_update()
        return self._adjust_pods(pods_to_update)

    def generate_change_map_release_all(self):
        """
        将当前 `--podfile-path` 中所有的 remote pods 进行发布，并翻转为 release pods
        只能对 remote pods 进行发布, e.g. PodA :git => 'xxx', :branch: 'xxx'
        local pods 请先完成提交操作推送到远端，并使用`--remoteize`转为 remote pods
        默认自动递增每个 pod 当前的version
        """
        self.clear_loaded_config()
        release_pods = self._collect_release_candidates(release_all=True)
        if not release_pods:
            log("No remote pods found in the Podfile specified by --podfile-path that need to be released.")
            return

        manager = ReleaseManager(self.args, self.parser)
        published_results = manager.publish(release_pods, release_all=True)
        success_map = {name: res for name, res in published_results.items() if res.success and res.new_version}
        if not success_map:
            warn("未成功发布任何 Pod。")
            return
        self._process_release_success(success_map, release_pods)
        pods_to_update = self.compare_pods_to_update()
        return self._adjust_pods(pods_to_update)
