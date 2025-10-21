import subprocess
import termios
import tty
import sys
from colorama import Fore, Style
from pod_switcher.logger import log, warn, error
from pod_switcher.podfile_parser import PodfileParser
import re
from pod_switcher.utils import diff_files

POD_DECLARATION_RE = re.compile(
    r'^(?P<indent>\s*)pod\s+(?P<quote>["\'])(?P<name>[^"\']+)(?P=quote)(?P<rest>.*)$'
)

class PodfileReplacer:
    def __init__(self, args, parser: PodfileParser, work_podfile: str):
        self.parser = parser
        self.args = args
        self.work_podfile = work_podfile

    def apply_changes(self, change_map: dict):
        log("[STEP] 正在应用 Podfile 变更映射...")

        with open(self.work_podfile, "r") as f:
            lines = f.readlines()

        parsed_lines = []
        pod_names_in_file = set()
        for idx, line in enumerate(lines):
            parsed = self._parse_pod_line_components(line)
            if parsed:
                parsed["index"] = idx
                parsed_lines.append(parsed)
                pod_names_in_file.add(parsed["name"])

        new_args_map = {}
        for pod_name, declaration in change_map.items():
            parsed_decl = self._parse_declaration(declaration)
            if not parsed_decl:
                warn(f"未能解析替换声明：{declaration}")
                continue
            new_args_map[pod_name] = parsed_decl["args"]

        for info in parsed_lines:
            name = info["name"]
            if name in new_args_map:
                info["original_line_for_log"] = info["raw_without_newline"].strip()
                info["args"] = new_args_map[name]
                info["changed"] = True

        missing_pods = sorted(set(change_map.keys()) - pod_names_in_file)
        for missing in missing_pods:
            warn(f"在 Podfile 中未找到 pod '{missing}'，跳过替换。")

        bases_with_args = [len(info["base"]) for info in parsed_lines if info["args"]]
        max_base_len = max(bases_with_args) if bases_with_args else 0

        new_lines = list(lines)
        for info in parsed_lines:
            base = info["base"]
            args = info["args"]
            comment = info["comment"]
            line_ending = info["line_ending"]

            if args:
                spaces = " " * (max_base_len - len(base))
                new_line = f"{base}, {spaces}{args}"
            else:
                new_line = base

            if comment:
                new_line += comment

            new_line += line_ending
            new_lines[info["index"]] = new_line

            if info.get("changed"):
                log(f"[CHANGE] 替换 pod 行：{info['original_line_for_log']} -> {new_line.strip()}")

        with open(self.work_podfile, "w") as f:
            f.writelines(new_lines)

        log("[STEP] 变更应用完成，正在对比 Podfile 差异...\n")
        diff_files(self.work_podfile, self.parser.path)
        print()

        if not self.args.auto_apply:
            log("是否应用变更并执行 pod install？输入 y 立即执行，输入 n 放弃（无需回车）...")
            choice = self._read_single_char()
            print()
            if choice.lower() == "y":
                log("[STEP] 正在覆盖原始 Podfile 并执行 pod install...")
                with open(self.work_podfile, "r") as src, open(self.parser.path, "w") as dst:
                    dst.writelines(src.readlines())
                self._run_pod_install()
            else:
                warn("[CANCELLED] 用户取消了 pod install 操作。")
        else:
            log("[STEP] 正在覆盖原始 Podfile 并执行 pod install...")
            with open(self.work_podfile, "r") as src, open(self.parser.path, "w") as dst:
                dst.writelines(src.readlines())
            self._run_pod_install()

    def _run_pod_install(self):
        log(f"[RUN] Running 'pod install' in {self.parser.path.parent}", Fore.GREEN)
        try:
            subprocess.run(["pod", "install", "--repo-update"], cwd=self.parser.path.parent, check=True)
            log("[DONE] pod install succeeded.", Fore.GREEN)
        except subprocess.CalledProcessError as e:
            error(f"pod install failed: {e}")

    def _read_single_char(self):
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            return sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _parse_pod_line_components(self, line: str):
        line_ending = ""
        if line.endswith("\r\n"):
            line_ending = "\r\n"
            content = line[:-2]
        elif line.endswith("\n"):
            line_ending = "\n"
            content = line[:-1]
        else:
            content = line

        match = POD_DECLARATION_RE.match(content)
        if not match:
            return None

        rest = match.group("rest")
        args_part, comment = self._split_comment(rest)
        args_part = args_part.strip()
        if args_part.startswith(","):
            args = args_part[1:].strip()
        else:
            args = args_part.strip()

        base = f"{match.group('indent')}pod {match.group('quote')}{match.group('name')}{match.group('quote')}"

        return {
            "name": match.group("name"),
            "args": args,
            "comment": comment,
            "line_ending": line_ending,
            "base": base,
            "raw_without_newline": content
        }

    def _parse_declaration(self, declaration: str):
        decl = declaration.strip()
        match = POD_DECLARATION_RE.match(decl)
        if not match:
            return None
        rest = match.group("rest")
        args_part, _ = self._split_comment(rest)
        args_part = args_part.strip()
        if args_part.startswith(","):
            args_part = args_part[1:].strip()
        return {"name": match.group("name"), "args": args_part.strip()}

    def _split_comment(self, text: str):
        in_single = False
        in_double = False
        escaped = False
        for idx, ch in enumerate(text):
            if ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == "'" and not escaped and not in_double:
                in_single = not in_single
            elif ch == '"' and not escaped and not in_single:
                in_double = not in_double
            elif ch == "#" and not in_single and not in_double:
                comment_start = idx
                while comment_start > 0 and text[comment_start - 1] in (" ", "\t"):
                    comment_start -= 1
                return text[:comment_start], text[comment_start:]
            elif escaped:
                escaped = False
                continue
            escaped = False
        return text, ""
