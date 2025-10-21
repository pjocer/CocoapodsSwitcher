
from pod_switcher.logger import log, error, warn
from pathlib import Path
import yaml, re

class PodfileLockParser:
    def __init__(self, podfile_lock_path: Path):
        self.podfile_lock_path = podfile_lock_path
        self.podfile_lock_analysis = {}
        if not self.podfile_lock_path.exists():
            error(f"Podfile.lock 不存在: {self.podfile_lock_path}")
        else:
            self._analyze_podlock_file()

    def _normalize_pod_name(self, name: str) -> str:
        """
        归一化 Pod 名称：
        - 去掉子 spec（取根名）
        - 去掉尾部的括号版本号
        - 去掉常见的比较运算符等
        """
        if not name:
            return name
        # 去掉括号版本号： "AFNetworking (3.2.1)" -> "AFNetworking"
        name = re.sub(r"\s*\([^)]+\)\s*$", "", name.strip())
        # 子 spec 转根名： "AFNetworking/Serialization" -> "AFNetworking"
        name = name.split("/")[0].strip()
        # 去掉依赖条件中的算符与版本，如 "YYCache (~> 1.0)" -> "YYCache"
        name = re.sub(r"\s*[~><=^\s]*\s*\d+(\.\d+)*.*$", "", name).strip()
        return name

    def _split_name_version(self, raw: str):
        """
        从 "AFNetworking (3.2.1)" 提取 (name, version)
        若没有版本，version 返回 None
        """
        m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", raw.strip())
        if m:
            return self._normalize_pod_name(m.group(1)), m.group(2).strip()
        return self._normalize_pod_name(raw), None

    def _safe_list(self, x):
        return x if isinstance(x, list) else []

    def _safe_dict(self, x):
        return x if isinstance(x, dict) else {}

    def _is_internal_dep(self, dep_name: str, all_roots: set) -> bool:
        return self._normalize_pod_name(dep_name) in all_roots

    def _topo_priority(self, node, deps_map, memo, visiting):
        """
        DFS 计算优先级：叶子=1，其它=1+max(children)
        - deps_map: {pod: [dep1, dep2, ...]} 名称已归一化且只含 root spec
        - memo/visiting 用于记忆化与环检测
        """
        if node in memo:
            return memo[node]
        if node in visiting:
            # 环路保护：遇环时，尽量不把层级拉爆，给个保守值 1
            return 1
        visiting.add(node)
        children = deps_map.get(node, [])
        if not children:
            memo[node] = 1
        else:
            memo[node] = 1 + max(self._topo_priority(c, deps_map, memo, visiting) for c in children)
        visiting.remove(node)
        return memo[node]

    def _parse_spec_repos(self, spec_repos_section):
        """
        SPEC REPOS:
        trunk:
            - AFNetworking
            - YYCache
        https://github.com/CocoaPods/Specs.git:
            - Alamofire
        返回 {pod_root_name: repo_key}
        """
        mapping = {}
        if isinstance(spec_repos_section, dict):
            for repo_key, pods in spec_repos_section.items():
                for p in self._safe_list(pods):
                    mapping[self._normalize_pod_name(str(p))] = repo_key
        return mapping

    def _parse_external_sources(self, section):
        """
        EXTERNAL SOURCES:
        SomePod:
            :path: ../SomePod
        返回 {pod_root_name: {source_dict}}
        """
        result = {}
        if isinstance(section, dict):
            for k, v in section.items():
                result[self._normalize_pod_name(str(k))] = v
        return result

    def _parse_spec_checksums(self, section):
        """
        SPEC CHECKSUMS:
        AFNetworking: 123abc...
        返回 {pod_root_name: checksum}
        """
        result = {}
        if isinstance(section, dict):
            for k, v in section.items():
                result[self._normalize_pod_name(str(k))] = str(v)
        return result

    def _parse_top_level_deps(self, section):
        """
        DEPENDENCIES:
        - AFNetworking (~> 3.2)
        - YYCache
        返回 set(root_names)
        """
        tops = set()
        if isinstance(section, list):
            for item in section:
                tops.add(self._normalize_pod_name(str(item)))
        return tops

    def _extract_pods_and_edges(self, pods_section):
        """
        解析 PODS 节并返回：
        - pod_versions: {pod_root: version or None}
        - deps_map: {pod_root: [dep_root, ...]} （仅内部依赖）
        - raw_deps_map: {pod_root: [可能包含外部项的原始依赖名]}
        - all_roots: set(pod_root)
        """
        pod_versions = {}
        deps_map = {}
        raw_deps_map = {}
        all_roots = set()

        # 第一遍：收集所有 root 名称（包括字典键或字符串项）
        for entry in self._safe_list(pods_section):
            if isinstance(entry, str):
                name, ver = self._split_name_version(entry)
                all_roots.add(name)
            elif isinstance(entry, dict):
                # 形如 {"AFNetworking (3.2.1)": ["YYCache (~> 1.0)"]}
                for k in entry.keys():
                    name, ver = self._split_name_version(k)
                    all_roots.add(name)

        # 第二遍：记录版本、依赖
        for entry in self._safe_list(pods_section):
            if isinstance(entry, str):
                name, ver = self._split_name_version(entry)
                pod_versions[name] = ver
                deps_map.setdefault(name, [])
                raw_deps_map.setdefault(name, [])
            elif isinstance(entry, dict):
                for k, v in entry.items():
                    name, ver = self._split_name_version(k)
                    pod_versions[name] = ver
                    raw_deps = [ self._normalize_pod_name(str(d)) for d in self._safe_list(v) ]
                    # 仅保留内部依赖（存在于 all_roots 中）
                    internal = [ d for d in raw_deps if d in all_roots and d != name ]
                    deps_map[name] = internal
                    raw_deps_map[name] = raw_deps

        # 填补无依赖的节点
        for n in all_roots:
            deps_map.setdefault(n, [])
            raw_deps_map.setdefault(n, [])
            pod_versions.setdefault(n, None)

        return pod_versions, deps_map, raw_deps_map, all_roots

    def _reverse_edges(self, deps_map):
        """
        deps_map: {pod: [dep1, dep2]} 方向为 pod -> its dependencies
        返回 rev: {dep: [pod_that_depends_on_dep]}
        """
        rev = {k: [] for k in deps_map.keys()}
        for pod, deps in deps_map.items():
            for d in deps:
                rev.setdefault(d, [])
                if pod not in rev[d]:
                    rev[d].append(pod)
        return rev

    def _safe_yaml_load(self, text: str):
        # 支持缺省安装
        if yaml is None:
            raise RuntimeError("未安装 PyYAML，请先 `pip install pyyaml`。")
        return yaml.safe_load(text)

    def _extract_version_from_dependency_string(self, dep_str: str):
        """
        从依赖字符串里尽量扒出版本约束（若有）
        如： "AFNetworking (~> 3.2)" -> "~> 3.2"
        """
        m = re.search(r"\(([^)]+)\)", dep_str)
        return m.group(1).strip() if m else None

    def _analyze_podlock_file(self):
        """
        分析 Podfile.lock，构建依赖图并计算优先级，结果写入 self.podfile_lock_analysis。

        结构：
        {
        "PodA": {
            "dependency_priority": 1,               # 该pod的依赖优先级
            "dependents": [...],                    # 依赖该组件的组件名
            "version": "x.y.z",                     # 版本号或 None
            "dependencies": [...],                  # 直接内部依赖（已归一化为 root 名称）
            "raw_dependencies": [...],              # 原始依赖（包含外部或子spec）
            "top_level": true/false,                # 是否来自 DEPENDENCIES
            "checksum": "...",                      # 来自 SPEC CHECKSUMS
            "spec_repo": "trunk or repo_url",       # 来自 SPEC REPOS
            "external_source": {...} or None,       # 来自 EXTERNAL SOURCES
            "declared_version_constraints": {...},  # 从 DEPENDENCIES 抓到的版本约束（若能解析到）
        },
        ...
        }
        """
        if not getattr(self, "podfile_lock_path", None):
            error("未设置 podfile_lock_path。")
            return {}

        lock_path = Path(self.podfile_lock_path)
        if not lock_path.exists():
            warn(f"Podfile.lock 不存在: {lock_path}")
            self.podfile_lock_analysis = {}
            return {}

        try:
            text = lock_path.read_text(encoding="utf-8")
            lock_data = self._safe_yaml_load(text) or {}

            pods_section = lock_data.get("PODS", [])
            deps_section = lock_data.get("DEPENDENCIES", [])
            spec_repos_section = lock_data.get("SPEC REPOS", {})
            spec_checksums_section = lock_data.get("SPEC CHECKSUMS", {})
            external_sources_section = lock_data.get("EXTERNAL SOURCES", {})

            # 1) 解析 PODS，得到版本、依赖、所有 root
            pod_versions, deps_map, raw_deps_map, all_roots = self._extract_pods_and_edges(pods_section)

            # 2) 解析顶层依赖集合
            top_level_roots = self._parse_top_level_deps(deps_section)

            # 3) 解析 spec repo / checksum / external sources
            repo_map = self._parse_spec_repos(spec_repos_section)
            checksum_map = self._parse_spec_checksums(spec_checksums_section)
            external_sources_map = self._parse_external_sources(external_sources_section)

            # 4) 从 DEPENDENCIES 粗略提取版本约束（若能对上 root 名称）
            declared_constraints = {}
            for item in self._safe_list(deps_section):
                s = str(item)
                root = self._normalize_pod_name(s)
                constraint = self._extract_version_from_dependency_string(s)
                if root:
                    declared_constraints[root] = constraint

            # 5) 计算被依赖反向映射
            rev_map = self._reverse_edges(deps_map)

            # 6) 计算优先级（拓扑深度：叶子=1）
            memo = {}
            for pod in all_roots:
                self._topo_priority(pod, deps_map, memo, visiting=set())

            # 7) 组装分析结果
            analysis = {}
            for pod in sorted(all_roots):
                analysis[pod] = {
                    "dependency_priority": int(memo.get(pod, 1)),
                    "dependents": sorted(rev_map.get(pod, [])),
                    "version": pod_versions.get(pod),
                    "dependencies": sorted(deps_map.get(pod, [])),
                    "raw_dependencies": sorted(raw_deps_map.get(pod, [])),
                    "top_level": pod in top_level_roots,
                    "checksum": checksum_map.get(pod),
                    "spec_repo": repo_map.get(pod),
                    "external_source": external_sources_map.get(pod),
                    "declared_version_constraints": {pod: declared_constraints.get(pod)} if declared_constraints.get(pod) else {}
                }

            # 保存到对象属性
            self.podfile_lock_analysis = analysis
            return analysis

        except Exception as e:
            error(f"解析 Podfile.lock 失败: {e}")
            self.podfile_lock_analysis = {}
            return {}
