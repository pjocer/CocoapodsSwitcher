import json
import subprocess
import sys
from pathlib import Path
from pod_switcher.logger import log, warn, error
import pod_switcher.constant as constant
import pod_switcher.utils as utils 
from pod_switcher.change_map_parser import ChangeMapParser
from pod_switcher.podfile_replacer import PodfileReplacer
from pod_switcher.podfile_parser import PodfileParser
from pod_switcher.revert_manager import VersionReverter
from colorama import Fore
from typing import List, Dict

class PodPreparationManager:
    def __init__(self, args, parser: PodfileParser):
        self.args = args
        self.parser = parser
        self._ensure_cache_dir()

    def _ensure_cache_dir(self):
        constant.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        constant.ORIGINAL_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        constant.ORIGINAL_FULL_ANALYSIS_FILE.parent.mkdir(parents=True, exist_ok=True)

    def _run_command_live(self, cmd: list, desc: str, live_output: bool = True):
        if live_output:
            log(f"开始执行：{desc} -> {' '.join(cmd)}")
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True
        )
        for line in process.stdout:
            if live_output:
                print(line, end="")
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError(f"{desc} 失败，返回码: {return_code}")
        if live_output:
            log(f"{desc} 执行完成")

    def _dump_control_console_result(self, data):
        return

    def _handle_localize(self, change_map_parser: ChangeMapParser, pods):
        change_map = change_map_parser.generate_change_map_localize(pods)
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map
    
    def _handle_localize_all(self, change_map_parser: ChangeMapParser):
        change_map = change_map_parser.generate_change_map_localize_all()
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map
    
    def _handle_remoteize(self, change_map_parser: ChangeMapParser, pods):
        change_map = change_map_parser.generate_change_map_remoteize(pods)
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map

    def _handle_remoteize_all(self, change_map_parser: ChangeMapParser):
        change_map = change_map_parser.generate_change_map_remoteize_all()
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map
    def _handle_release(self, change_map_parser: ChangeMapParser, pods):
        change_map = change_map_parser.generate_change_map_release(pods)
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map

    def _handle_release_all(self, change_map_parser: ChangeMapParser):
        change_map = change_map_parser.generate_change_map_release_all()
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map

    def _handle_release_with_versions(self, change_map_parser: ChangeMapParser, pods):
        change_map = change_map_parser.generate_change_map_release(pods)
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map

    def _handle_revert_version_simple(self, pods: Dict[str, str]):
        log("Update pod spec repos...", Fore.CYAN)
        self.parser.analyze_all_podspec_repos()
        reverter = VersionReverter(self.parser)
        reverter.revert(pods, simple=True)
        return None
    
    def _handle_config(self, change_map_parser: ChangeMapParser):
        change_map = change_map_parser.generate_change_map()
        if not change_map:
            log("No changes required. Exiting.")
            return None
        return change_map

    def prepare(self) -> tuple[str, str]:
        try:
            log(f"准备解析数据...")
            current_step = "load cached user config"
            # STEP 1: 解析 缓存配置 信息
            if Path(constant.DEFAULT_USER_CONFIG).exists():
                try:
                    with open(constant.DEFAULT_USER_CONFIG, "r", encoding="utf-8") as f:
                        file_config = json.load(f)
                        log(f"Using config:\n{json.dumps(file_config, indent=2)}")
                except Exception as e:
                    warn(f"无法读取缓存配置 {constant.DEFAULT_USER_CONFIG}: {e}")

            # STEP 2: 解析 Pods 信息
            current_step = "analysis pods info"
            log(f"正在解析 pod...", Fore.GREEN)
            self.parser.parse_pod_info()

            # STEP 3: 拷贝 Podfile 到缓存
            current_step = "copy podfile to cache"
            if self.parser.is_all_simple_version():
                self.parser.copy_to(constant.ORIGINAL_FILE)
                log(f"原始Podfile全部为简单依赖，拷贝至 {constant.ORIGINAL_FILE}")
            elif not constant.ORIGINAL_FILE.exists():
                warn(f"首次执行时，建议原始依赖项全部为{constant.POD_TYPE_RELEASE}依赖：{self.args.podfile_path}")
            else:
                log(f"检测到复杂依赖配置，仅拷贝至 {constant.WORK_FILE}")
            self.parser.copy_to(constant.WORK_FILE)

            # STEP 4: 写入缓存
            current_step = "write analysis result to cache"
            with constant.ORIGINAL_CONFIG_FILE.open("w", encoding="utf-8") as f:
                json.dump(self.parser.original_switch_config, f, indent=2, ensure_ascii=False)
            with constant.ORIGINAL_FULL_ANALYSIS_FILE.open("w", encoding="utf-8") as f:
                json.dump(self.parser.full_analysis, f, indent=2, ensure_ascii=False)
            with constant.POD_LOCK_ANALYSIS_FILE.open("w", encoding="utf-8") as f:
                json.dump(self.parser.podfile_lock_parser.podfile_lock_analysis, f, indent=2, ensure_ascii=False)

            log(f"已将解析结果写入到 {constant.CACHE_DIR}/*.json", Fore.CYAN)

            # STEP 5: 执行翻转"
            if self.args.command == "execute":
                change_map_parser = ChangeMapParser(self.args, self.parser)
                change_map = {}
                if self.args.localize:
                    current_step = "execute localize"
                    for pod in self.args.localize:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    change_map = self._handle_localize(change_map_parser, self.args.localize)
                elif self.args.localize_all:
                    current_step = "execute localize all"
                    change_map = self._handle_localize_all(change_map_parser)
                elif self.args.remoteize:
                    current_step = "execute remoteize"
                    for pod in self.args.remoteize:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    if not self.parser.is_pod_operable(pods=self.args.remoteize):
                        sys.exit()
                    change_map = self._handle_remoteize(change_map_parser, self.args.remoteize)
                elif self.args.remoteize_all:
                    current_step = "execute remoteize all"
                    if not self.parser.is_pod_operable(type=constant.POD_TYPE_LOCAL):
                        sys.exit()
                    change_map = self._handle_remoteize_all(change_map_parser)
                elif self.args.revert_versions:
                    current_step = "execute revert version"
                    target_pods = list(self.args.revert_versions.keys())
                    for pod in target_pods:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    log("Update pod spec repos...", Fore.CYAN)
                    self.parser.analyze_all_podspec_repos()
                    reverter = VersionReverter(self.parser)
                    reverter.revert(self.args.revert_versions)
                    change_map = None
                elif self.args.revert_versions_simple:
                    current_step = "execute revert version simple"
                    target_pods = list(self.args.revert_versions_simple.keys())
                    for pod in target_pods:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    self._handle_revert_version_simple(self.args.revert_versions_simple)
                    change_map = None
                elif self.args.release_versions:
                    current_step = "execute release version"
                    target_pods = list(self.args.release_versions.keys())
                    for pod in target_pods:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    if not self.parser.is_pod_operable(pods=target_pods):
                        sys.exit()
                    log("Update pod spec repos...", Fore.CYAN)
                    self.parser.analyze_all_podspec_repos()
                    change_map = self._handle_release_with_versions(change_map_parser, target_pods)
                elif self.args.release:
                    current_step = "execute release"
                    for pod in self.args.release:
                        if not self.parser.full_analysis.get(pod):
                            error(f"{pod} not found...")
                            sys.exit()
                    if not self.parser.is_pod_operable(pods=self.args.release):
                        sys.exit()
                    log("Update pod spec repos...", Fore.CYAN)
                    self.parser.analyze_all_podspec_repos()
                    change_map = self._handle_release(change_map_parser, self.args.release)
                elif self.args.release_all:
                    current_step = "execute release all"
                    if not self.parser.is_pod_operable(type=constant.POD_TYPE_REMOTE):
                        sys.exit()
                    log("Update pod spec repos...", Fore.CYAN)
                    self.parser.analyze_all_podspec_repos()
                    change_map = self._handle_release_all(change_map_parser)
                elif self.args.config:
                    current_step = "execute config"
                    if not self.parser.is_pod_operable():
                        sys.exit()
                    log("Update pod spec repos...", Fore.CYAN)
                    self.parser.analyze_all_podspec_repos()
                    change_map = self._handle_config(change_map_parser)

                if change_map:
                    current_step = "apply changes"
                    replacer = PodfileReplacer(self.args, self.parser, str(constant.WORK_FILE))
                    replacer.apply_changes(change_map) 
            else:
                log("已保存配置，但未执行任何操作。你可以执行 `pod_switcher execute --help` 来切换 Pod。", Fore.CYAN)
                sys.exit()

            return str(constant.ORIGINAL_FILE if constant.ORIGINAL_FILE.exists() else ""), str(constant.WORK_FILE)

        except Exception as e:
            error(f"Failed to prepare Podfiles(step for {current_step}): {e}")
            sys.exit()
