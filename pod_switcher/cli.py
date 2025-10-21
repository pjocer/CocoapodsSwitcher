import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pod_switcher.constant as constant
from pod_switcher.logger import log, warn
from pod_switcher.utils import to_abs


PROFILE_DEFAULT = "default"


# --------------------------------------------------------------------------- #
# Defaults helpers
# --------------------------------------------------------------------------- #

def _load_user_defaults() -> Dict[str, Any]:
    """Load persisted CLI defaults, handling legacy layout gracefully."""
    path = Path(constant.DEFAULT_USER_CONFIG)
    if not path.exists():
        return {"profiles": {}, "active_profile": None}

    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:  # pragma: no cover - defensive
        warn(f"无法读取缓存配置 {constant.DEFAULT_USER_CONFIG}: {exc}")
        return {"profiles": {}, "active_profile": None}

    if "profiles" not in data:
        migrated = {
            "podfile_path": data.get("podfile_path", ""),
            "config_path": data.get("config_path", ""),
            "local_pods_root": data.get("local_pods_root", ""),
            "auto_apply": bool(data.get("auto_apply", True)),
        }
        data = {"profiles": {PROFILE_DEFAULT: migrated}, "active_profile": PROFILE_DEFAULT}
    return data


def _save_user_defaults(data: Dict[str, Any]) -> None:
    path = Path(constant.DEFAULT_USER_CONFIG)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def _default_config_path(profile_slug: str) -> str:
    return to_abs(constant.PROFILE_CONFIG_DIR / f"{profile_slug}.json")


def _ensure_config_file(path_str: str) -> None:
    path = Path(path_str)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    template = {"local": [], "remote": [], "release": []}
    with path.open("w", encoding="utf-8") as fh:
        fh.write(constant.SWITCH_INTRODUCE.strip() + "\n")
        json.dump(template, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


# --------------------------------------------------------------------------- #
# Profile display helpers
# --------------------------------------------------------------------------- #

def _print_profiles(defaults: Dict[str, Any]) -> None:
    profiles = defaults.get("profiles", {})
    active = defaults.get("active_profile")
    if not profiles:
        log("暂无已保存的 profile。")
        return
    log("已保存的 profile ( * 表示当前激活 )：")
    for name, cfg in profiles.items():
        marker = "*" if name == active else " "
        podfile = cfg.get("podfile_path") or "-"
        print(f"  {marker} {name}: {podfile}")


def _interactive_select_profile(defaults: Dict[str, Any]) -> Optional[str]:
    """Provide an interactive picker (when possible) to choose a profile."""
    profiles = defaults.get("profiles", {})
    if not profiles or not sys.stdin.isatty() or not sys.stdout.isatty():
        return None
    try:
        import curses
    except Exception:
        return None

    profile_names = list(profiles.keys())
    active = defaults.get("active_profile")
    index = profile_names.index(active) if active in profile_names else 0

    def _render(stdscr):
        nonlocal index
        curses.curs_set(0)
        stdscr.nodelay(False)
        while True:
            stdscr.clear()
            stdscr.addstr(0, 0, "使用上下键选择 profile, 回车确认, q 退出", curses.A_BOLD)
            for idx, name in enumerate(profile_names):
                prefix = "> " if idx == index else "  "
                detail = profiles[name].get("podfile_path") or "-"
                line = f"{prefix}{name}  [{detail}]"
                if idx == index:
                    stdscr.addstr(idx + 2, 0, line, curses.A_REVERSE)
                else:
                    stdscr.addstr(idx + 2, 0, line)
            key = stdscr.getch()
            if key in (curses.KEY_UP, ord("k")):
                index = (index - 1) % len(profile_names)
            elif key in (curses.KEY_DOWN, ord("j")):
                index = (index + 1) % len(profile_names)
            elif key in (curses.KEY_ENTER, 10, 13):
                return profile_names[index]
            elif key in (27, ord("q")):
                return None

    try:
        return curses.wrapper(_render)
    except Exception:  # pragma: no cover - safety
        return None


# --------------------------------------------------------------------------- #
# Argument builder helpers
# --------------------------------------------------------------------------- #

def _build_execute_subparser(subparsers: argparse._SubParsersAction) -> None:
    exec_parser = subparsers.add_parser(
        "execute",
        help=("执行 execute --help 查看支持的翻转指令执行实际 Pod 操作:e.g. execute --localize SomePodA SomePodB"),
    )
    exec_parser.add_argument(
        "--config",
        action="store_true",
        help="使用配置表解析翻转",
    )
    exec_parser.add_argument(
        "--remoteize",
        nargs="+",
        metavar="POD",
        help=(
            "将指定的 local/release pods 转为 remote pods"
            "默认使用该 Pod 当前所处的 branch/tag"
            "e.g. pod_swticher execute --remoteize GSRouter GSOBaseKit"
        ),
    )
    exec_parser.add_argument(
        "--remoteize-all",
        action="store_true",
        help=(
            "将当前 `--podfile-path` 中所有的 local pods 转为 remote pods"
            "默认使用 Pod 当前所处的 branch/commit"
            "e.g. pod_swticher execute --remoteize-all"
        ),
    )
    exec_parser.add_argument(
        "--localize",
        nargs="+",
        metavar="POD",
        help=(
            "将指定的 remote/release pods 转为 local pods"
            "e.g. pod_swticher execute --localize GSRouter GSOBaseKit"
        ),
    )
    exec_parser.add_argument(
        "--localize-all",
        action="store_true",
        help=(
            "将当前 `--podfile-path` 中所有的 remote pods 转为 local pods"
            "e.g. pod_switcher execute --localize-all"
        ),
    )
    exec_parser.add_argument(
        "--release",
        nargs="+",
        metavar="POD",
        help=(
            "将指定 remote pods 进行发布, 并翻转为 release pods"
            "只能对 remote pods 进行发布, e.g. PodA :git => 'xxx', :branch: 'xxx'"
            "local pods 请先完成提交操作推送到远端，并使用`--remoteize`转为 remote pods"
            "默认自动递增当前version, 请确保当前分支代码是当前version commit的后代"
            " e.g. pod_swticher execute --release GSRouter GSOBaseKit"
        ),
    )
    exec_parser.add_argument(
        "--release-all",
        action="store_true",
        help=(
            "将当前 `--podfile-path` 中所有的 remote pods 进行发布，并翻转为 release pods"
            "只能对 remote pods 进行发布, e.g. PodA :git => 'xxx', :branch: 'xxx'"
            "local pods 请先完成提交操作推送到远端，并使用`--remoteize`转为 remote pods"
            "默认自动递增当前version, 请确保当前分支代码是当前version commit的后代"
            "e.g. pod_switcher execute --release-all"
        ),
    )
    exec_parser.add_argument(
        "--release-version",
        nargs="+",
        metavar="POD=VERSION",
        help="在发布流程中为指定 Pod 设定目标版本号，格式如 PodA=1.4.6；可重复传入多个",
    )
    exec_parser.add_argument(
        "--revert-version",
        nargs="+",
        metavar="POD=VERSION",
        help="撤回指定 Pod 的发布版本，格式如 PodA=1.4.6；可重复传入多个",
    )
    exec_parser.add_argument(
        "--revert-version-simple",
        nargs="+",
        metavar="POD=VERSION",
        help="仅删除指定 Pod 指定版本的 tag 与私有源记录，格式如 PodA=1.4.6；可重复传入多个",
    )


def _build_worker_subparser(subparsers: argparse._SubParsersAction) -> None:
    worker_parser = subparsers.add_parser("release-worker", help="内部使用：单独发布指定 Pod")
    worker_parser.add_argument("--pod", required=True, help="需要发布的 Pod 名称")
    worker_parser.add_argument("--status-file", required=True, help="发布状态写入的文件路径")
    worker_parser.add_argument("--task-payload", required=True, help="任务载荷文件路径")
    worker_parser.add_argument("--release-version", help="指定此次发布的目标版本号")
    worker_parser.add_argument(
        "--skip-cache-clean",
        action="store_true",
        help="跳过缓存清理步骤（内部使用）",
    )


def _build_parser(defaults: Dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="在目标 Podfile 中切换本地和远程依赖的工具。"
    )
    parser.add_argument("--profile", help="指定要使用的 profile 名称，未传入时使用最近一次的 profile。")
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="列出所有已保存的 profile 并退出。",
    )
    parser.add_argument(
        "--clean-cache",
        action="store_true",
        help="清理目标 profile 的缓存与配置后退出。",
    )
    parser.add_argument(
        "--clean-cache-all",
        action="store_true",
        help="清理所有 profile 的缓存与配置后退出。",
    )
    parser.add_argument("--podfile-path", help="目标工程的原始 Podfile 文件路径。首次保存或需要更新时传入。")
    parser.add_argument("--local-pods-root", help="包含所有本地 Pod 文件夹的根目录。首次保存或需要更新时传入。")
    parser.add_argument("--config-path", help="Pod 切换配置文件路径，不传入时使用 profile 对应的默认路径。")

    auto_group = parser.add_mutually_exclusive_group()
    auto_group.add_argument(
        "--auto-apply",
        dest="auto_apply_override",
        action="store_const",
        const=True,
        help="启用自动应用 Podfile 并执行 `pod install`。",
    )
    auto_group.add_argument(
        "--no-auto-apply",
        dest="auto_apply_override",
        action="store_const",
        const=False,
        help="禁用自动应用 Podfile 并执行 `pod install`。",
    )
    parser.set_defaults(auto_apply_override=None)

    subparsers = parser.add_subparsers(dest="command", help="翻转指令")
    _build_execute_subparser(subparsers)
    _build_worker_subparser(subparsers)
    return parser


# --------------------------------------------------------------------------- #
# Argument post-processing helpers
# --------------------------------------------------------------------------- #

def _handle_profile_selection(parser: argparse.ArgumentParser, defaults: Dict[str, Any], args) -> None:
    if not getattr(args, "list_profiles", False):
        return
    selected = _interactive_select_profile(defaults)
    if selected:
        defaults["active_profile"] = selected
        _save_user_defaults(defaults)
        log(f"已切换到 profile: {selected}")
    else:
        _print_profiles(defaults)
    parser.exit()


def _parse_release_versions(parser: argparse.ArgumentParser, args) -> Dict[str, str]:
    if args.command != "execute":
        return {}
    raw = getattr(args, "release_version", None)
    if not raw:
        return {}

    result: Dict[str, str] = {}
    for item in raw:
        if "=" not in item:
            parser.error(f"--release-version 参数格式错误：{item}，应为 PodName=Version")
        name, version = item.split("=", 1)
        name = name.strip()
        version = version.strip()
        if not name or not version:
            parser.error(f"--release-version 参数格式错误：{item}，Pod 名称与版本号均不能为空")
        result[name] = version

    if args.release or args.release_all or getattr(args, "revert_version", None) or getattr(args, "revert_version_simple", None):
        parser.error("--release-version 与 --release/--release-all/--revert-version/--revert-version-simple 互斥，请仅选择一种操作。")
    return result


def _parse_revert_versions(parser: argparse.ArgumentParser, args) -> Dict[str, str]:
    if args.command != "execute":
        return {}
    raw = getattr(args, "revert_version", None)
    if not raw:
        return {}

    result: Dict[str, str] = {}
    for item in raw:
        if "=" not in item:
            parser.error(f"--revert-version 参数格式错误：{item}，应为 PodName=Version")
        name, version = item.split("=", 1)
        name = name.strip()
        version = version.strip()
        if not name or not version:
            parser.error(f"--revert-version 参数格式错误：{item}，Pod 名称与版本号均不能为空")
        result[name] = version

    if args.release or args.release_all or getattr(args, "release_version", None) or getattr(args, "revert_version_simple", None):
        parser.error("--revert-version 与 --release/--release-all/--release-version/--revert-version-simple 互斥，请仅选择一种操作。")
    return result


def _parse_revert_versions_simple(parser: argparse.ArgumentParser, args) -> Dict[str, str]:
    if args.command != "execute":
        return {}
    raw = getattr(args, "revert_version_simple", None)
    if not raw:
        return {}

    result: Dict[str, str] = {}
    for item in raw:
        if "=" not in item:
            parser.error(f"--revert-version-simple 参数格式错误：{item}，应为 PodName=Version")
        name, version = item.split("=", 1)
        name = name.strip()
        version = version.strip()
        if not name or not version:
            parser.error(f"--revert-version-simple 参数格式错误：{item}，Pod 名称与版本号均不能为空")
        result[name] = version

    if args.release or args.release_all or getattr(args, "release_version", None) or getattr(args, "revert_version", None):
        parser.error("--revert-version-simple 与 --release/--release-all/--release-version/--revert-version 互斥，请仅选择一种操作。")
    return result


def _determine_profile(args, defaults: Dict[str, Any]) -> tuple[str, Dict[str, Any], str]:
    profile_name = args.profile or defaults.get("active_profile") or PROFILE_DEFAULT
    profile_entry = defaults.get("profiles", {}).get(profile_name, {}).copy()
    profile_slug = constant.generate_profile_slug(profile_name)
    return profile_name, profile_entry, profile_slug


def _resolve_runtime_paths(
    parser: argparse.ArgumentParser,
    args,
    profile_entry: Dict[str, Any],
    profile_slug: str,
) -> tuple[str, str, str, bool]:
    podfile_path = args.podfile_path or profile_entry.get("podfile_path")
    if not podfile_path:
        parser.error("需要提供 --podfile-path 或在已保存的 profile 中设置该值。")

    local_root = args.local_pods_root or profile_entry.get("local_pods_root")
    if not local_root:
        parser.error("需要提供 --local-pods-root 或在已保存的 profile 中设置该值。")

    config_path = args.config_path or profile_entry.get("config_path") or _default_config_path(profile_slug)

    podfile_path = to_abs(podfile_path)
    local_root = to_abs(local_root)
    config_path = to_abs(config_path)
    _ensure_config_file(config_path)

    auto_apply = profile_entry.get("auto_apply", True)
    if args.auto_apply_override is not None:
        auto_apply = args.auto_apply_override

    return podfile_path, local_root, config_path, bool(auto_apply)


def _persist_profile(
    defaults: Dict[str, Any],
    profile_name: str,
    podfile_path: str,
    local_root: str,
    config_path: str,
    auto_apply: bool,
) -> None:
    defaults.setdefault("profiles", {})[profile_name] = {
        "podfile_path": podfile_path,
        "config_path": config_path,
        "local_pods_root": local_root,
        "auto_apply": auto_apply,
    }
    defaults["active_profile"] = profile_name
    _save_user_defaults(defaults)


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #

def parse_arguments():
    defaults = _load_user_defaults()
    parser = _build_parser(defaults)
    args = parser.parse_args()

    _handle_profile_selection(parser, defaults, args)

    if getattr(args, "clean_cache_all", False):
        args._defaults_data = defaults
        return args

    release_versions = _parse_release_versions(parser, args)
    revert_versions = _parse_revert_versions(parser, args)
    revert_versions_simple = _parse_revert_versions_simple(parser, args)
    if (release_versions and revert_versions) or (release_versions and revert_versions_simple):
        parser.error("--release-version 与 --revert-version/--revert-version-simple 互斥，请仅选择一种操作。")
    if revert_versions and revert_versions_simple:
        parser.error("--revert-version 与 --revert-version-simple 互斥，请仅选择一种操作。")
    args.release_versions = release_versions
    args.revert_versions = revert_versions
    args.revert_versions_simple = revert_versions_simple

    profile_name, profile_entry, profile_slug = _determine_profile(args, defaults)

    if getattr(args, "clean_cache", False):
        args.profile = profile_name
        args.profile_slug = profile_slug
        args._defaults_data = defaults
        args.config_path = args.config_path or profile_entry.get("config_path") or _default_config_path(profile_slug)
        return args

    podfile_path, local_root, config_path, auto_apply = _resolve_runtime_paths(
        parser, args, profile_entry, profile_slug
    )

    _persist_profile(defaults, profile_name, podfile_path, local_root, config_path, auto_apply)

    args.podfile_path = podfile_path
    args.local_pods_root = local_root
    args.config_path = config_path
    args.auto_apply = auto_apply
    args.profile = profile_name
    args.profile_slug = profile_slug
    args._defaults_data = defaults

    return args
