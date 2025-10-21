from pathlib import Path
import re
from enum import Enum

def _sanitize_profile_key(raw: str) -> str:
    candidate = (raw or "").strip()
    if not candidate:
        candidate = "default"
    sanitized = re.sub(r"[^a-zA-Z0-9_-]+", "_", candidate)
    sanitized = sanitized.strip("_").lower()
    return sanitized or "default"

class GitBranchSyncStatus(Enum):
    FAILED = "FAILED"
    LOCAL_DIRTY = "LOCAL_DIRTY"
    LOCAL_AHEAD_OF_REMOTE = "LOCAL_AHEAD_OF_REMOTE"
    LOCAL_BEHIND_REMOTE = "LOCAL_BEHIND_REMOTE"
    LOCAL_IN_SYNC_WITH_REMOTE = "LOCAL_IN_SYNC_WITH_REMOTE"
    LOCAL_DIVERGED_FROM_REMOTE = "LOCAL_DIVERGED_FROM_REMOTE"

# 当前脚本根目录：pod_switcher/
ROOT_DIR = Path(__file__).resolve().parent

# 配置目录
CONFIG_DIR = ROOT_DIR / "config"
PROFILE_CONFIG_DIR = CONFIG_DIR / "profiles"
DEFAULT_SWITCH_CONFIG_TEMPLATE = CONFIG_DIR / "switch_config.json"
DEFAULT_USER_CONFIG = CONFIG_DIR / "user_defaults.json"

# 缓存根目录
CACHE_ROOT_DIR = ROOT_DIR / "cache"

ACTIVE_PROFILE = "default"
ACTIVE_PROFILE_SLUG = "default"

def set_active_profile(profile_name: str):
    global ACTIVE_PROFILE, ACTIVE_PROFILE_SLUG
    ACTIVE_PROFILE = profile_name or "default"
    ACTIVE_PROFILE_SLUG = _sanitize_profile_key(ACTIVE_PROFILE)
    _apply_profile_paths(ACTIVE_PROFILE_SLUG)

def generate_profile_slug(profile_name: str) -> str:
    return _sanitize_profile_key(profile_name)

def _apply_profile_paths(slug: str):
    global CACHE_DIR, ORIGINAL_FILE, WORK_FILE, ORIGINAL_CONFIG_FILE, ORIGINAL_FULL_ANALYSIS_FILE, PODSPEC_REPOS_FILE, POD_LOCK_ANALYSIS_FILE
    cache_dir = CACHE_ROOT_DIR / slug
    CACHE_DIR = cache_dir
    ORIGINAL_FILE = cache_dir / "original_podfile"
    WORK_FILE = cache_dir / "work_podfile"
    ORIGINAL_CONFIG_FILE = cache_dir / "original_switch_config.json"
    ORIGINAL_FULL_ANALYSIS_FILE = cache_dir / "original_podfile_full_analysis.json"
    PODSPEC_REPOS_FILE = cache_dir / "podspec_repos_analysis.json"
    POD_LOCK_ANALYSIS_FILE = cache_dir / "podlock_file_analysis.json"

# 初始化默认 profile 路径
_apply_profile_paths(ACTIVE_PROFILE_SLUG)

# 缓存文件路径

GSO_POD_SPEC_REPO = "GSOSpecs"
GS_POD_SPEC_REPO = "GSSpecs"
# 排除的组件名，解析后会发生变更，变更为当前环境下的spec repo文件夹名称
EXCLUDED_DIRS = [GSO_POD_SPEC_REPO, GS_POD_SPEC_REPO] 
# BILI POD 源
BILI_PODSPEC_REPOS = [GSO_POD_SPEC_REPO, GS_POD_SPEC_REPO]

# 私有pod spec repos
GSOSPECS_URL = "git@git.bilibili.co:game/mfe/gamesdk/ios/gsospecs.git"
BGSSPECS_URL = "git@git.bilibili.co:game/mfe/gamesdk/ios/bgsspecs.git"

# 辅助正则
SIMPLE_VERSION_PATTERN = re.compile(r"""^\s*pod\s+['"](?P<name>[^'"]+)['"]\s*,\s*['"](?P<version>[^'"]+)['"]""")
POD_LINE_PATTERN = re.compile(r"""^\s*pod\s+['"](?P<name>[^'"]+)['"]\s*(?:,\s*(?P<params>.+))?$""")
POD_KV_PATTERN = re.compile(r""":(?P<key>\w+)\s*=>\s*['"](?P<value>[^'"]+)['"]""")

# Pod类型
POD_TYPE_RELEASE = "remote_version"
POD_TYPE_REMOTE = "remote_complex"
POD_TYPE_LOCAL = "local"

# 注释
SWITCH_INTRODUCE = """
/* 自动翻转配置说明

该 JSON 文件用于控制 pod 切换工具中的“翻转”操作，即在本地引用、本地缓存引用、远程分支/tag/commit 依赖、发布版本之间自动转换。

结构如下：

{
  "local": [ string... ],
  "remote": [ { name, use_local_original_cache?, params? }... ],
  "release": [ { name, use_local_original_cache?, version }... ]
}

各字段含义如下：

1. local: 
   - 需要被翻转为本地依赖的pod列表，本地依赖的前提是脚本运行参数`--local-pods-root`路径下必须包含该pod，按需填写。
   - 若`--local-pods-root`路径下存在该pod，`--podfile-path`中对应pod的依赖方式将被替换为：`pod 'xxx', :path => '/your/local/path'`
   - 每个对象包含字段：
    - name: Pod 名称
    - use_local_original_cache (bool): 是否应用本地pod仓库的缓存
    - params: 指定远程参数（branch/tag/commit 任一，优先级为 tag > branch > commit）

2. remote: 
   - 需要被翻转为远程branch/tag/commit 的 Pod
   - 每个对象包含字段：
     - name: Pod 名称
     - use_local_original_cache (bool): 是否应用本地pod仓库的缓存
       - true：将直接解析本地对应pod仓库下的branch、git地址等信息
       - false：将应用params中的配置信息
     - params: 指定远程参数（branch/tag/commit 任一，优先级为 tag > branch > commit）

3. release:
   - 表示需要切换为远程稳定发布版本（即 CocoaPods 上发布的版本）
   - 每个对象包含字段：
     - name: Pod 名称
     - use_local_original_cache (bool): 是否应用本地pod仓库的缓存
       - true：将直接应用原始`--podfile-path`中对应pod的version，忽略该配置下的version字段
       - false：直接使用该配置下的version字段
     - version: 指定的版本号，若`use_local_original_cache`为false则必填，否则可不填

注意事项：
- 该文件用于控制哪些 pod 进行切换，未在其中列出的 pod 默认不进行替换。
- 同一 pod 不应同时出现在多个列表中，否则行为未定义。
- 所有键值字段区分大小写。
*/
"""
