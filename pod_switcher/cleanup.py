import json
import shutil
from pathlib import Path
from colorama import Fore
import pod_switcher.constant as constant
from pod_switcher.logger import log, warn, error


def clean_cache(profile_name: str, profile_slug: str, config_path: str, defaults_data: dict):
    log(f"开始清理 profile '{profile_name}' 的缓存与配置...", Fore.CYAN)
    _remove_cache_directory(profile_slug)
    if config_path:
        _remove_switch_config(Path(config_path))
    _reset_profile_defaults(profile_name, defaults_data, remove_entry=False)
    _save_user_defaults(defaults_data)
    log("缓存清理完毕。", Fore.GREEN)


def clean_cache_all(defaults_data: dict):
    log("开始清理所有 profile 的缓存与配置...", Fore.CYAN)
    profiles = list(defaults_data.get("profiles", {}).keys())
    for name in profiles:
        slug = constant.generate_profile_slug(name)
        config_path = defaults_data["profiles"][name].get("config_path", "")
        _remove_cache_directory(slug)
        if config_path:
            _remove_switch_config(Path(config_path))
    _remove_unused_cache_entries()
    _remove_all_profile_configs()
    defaults_data["profiles"] = {}
    defaults_data["active_profile"] = None
    _save_user_defaults(defaults_data)
    log("已清理所有 profile。", Fore.GREEN)


def _remove_cache_directory(profile_slug: str):
    cache_root = constant.CACHE_ROOT_DIR
    target_dir = cache_root / profile_slug
    if target_dir.exists():
        try:
            shutil.rmtree(target_dir)
            log(f"已删除缓存目录：{target_dir}")
        except Exception as exc:
            warn(f"删除缓存目录失败 {target_dir}: {exc}")
    else:
        log(f"缓存目录不存在或已删除：{target_dir}")


def _remove_unused_cache_entries():
    cache_root = constant.CACHE_ROOT_DIR
    if not cache_root.exists():
        return
    for entry in cache_root.iterdir():
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
                log(f"已删除缓存目录：{entry}")
            else:
                entry.unlink()
                log(f"已删除缓存文件：{entry}")
        except Exception as exc:
            warn(f"删除缓存条目失败 {entry}: {exc}")


def _remove_switch_config(config_path: Path):
    try:
        if config_path.exists():
            config_path.unlink()
            log(f"已删除配置文件：{config_path}")
    except Exception as exc:
        error(f"删除 {config_path} 失败：{exc}")


def _reset_profile_defaults(profile_name: str, defaults_data: dict, remove_entry: bool = False):
    profiles = defaults_data.setdefault("profiles", {})
    if remove_entry and profile_name in profiles:
        profiles.pop(profile_name, None)
    else:
        profiles[profile_name] = {
            "podfile_path": "",
            "config_path": "",
            "local_pods_root": "",
            "auto_apply": False
        }
    if defaults_data.get("active_profile") == profile_name:
        defaults_data["active_profile"] = None


def _remove_all_profile_configs():
    profiles_dir = constant.PROFILE_CONFIG_DIR
    if not profiles_dir.exists():
        return
    for entry in profiles_dir.iterdir():
        if entry.is_file() and entry.suffix == ".json":
            try:
                entry.unlink()
                log(f"已删除 profile 配置文件：{entry}")
            except Exception as exc:
                warn(f"删除 profile 配置失败 {entry}: {exc}")


def _save_user_defaults(data: dict):
    defaults_path = Path(constant.DEFAULT_USER_CONFIG)
    try:
        defaults_path.parent.mkdir(parents=True, exist_ok=True)
        with defaults_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        log(f"已更新用户默认配置：{defaults_path}")
    except Exception as exc:
        error(f"更新 {defaults_path} 失败：{exc}")
