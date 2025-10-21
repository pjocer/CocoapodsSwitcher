import argparse

def parse_arguments():
    parser = argparse.ArgumentParser(
        description="GitLab Group 克隆工具：递归分析 Group 下的所有子项目，并按需克隆到本地。使用前，关闭私人VPN，暂不支持自动切换VPN配置",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--host",
        default="https://git.bilibili.co",
        help="GitLab 服务器地址，如 https://git.example.com"
    )
    parser.add_argument(
        "--token",
        required=True,
        help="GitLab 私人访问令牌（read_repository & read_api 权限）"
    )
    parser.add_argument(
        "--group",
        required=True,
        help="GitLab Group 路径，如 game/mfe/gamesdk/ios"
    )
    parser.add_argument(
        "--dest",
        default="~/bilibili/LocalPods",
        help="本地克隆路径"
    )
    parser.add_argument(
        "--auto-clone",
        action="store_false",
        help="分析完成后是否直接进行克隆，默认False：询问用户是否进行下一步"
    )

    parser.add_argument(
        "--flatten",
        action="store_true",
        help="将所有仓库直接克隆在目标目录下（不保留 Group 子目录层级，默认False）"
    )
    parser.add_argument(
        "--force-clone",
        action="store_true",
        help="强制克隆所有仓库，即使本地已存在仓库目录也将重新克隆（默认False）"
    )

    clone_group = parser.add_mutually_exclusive_group()
    clone_group.add_argument(
        "--clone",
        action="store_true",
        help="使用完整克隆（默认分支全部提交）"
    )
    clone_group.add_argument(
        "--clone-shallow",
        action="store_true",
        help="使用浅克隆模式（默认行为，--depth=1 --filter=blob:none）"
    )

    args = parser.parse_args()
    if not args.clone and not args.clone_shallow:
        args.clone_shallow = True

    return args