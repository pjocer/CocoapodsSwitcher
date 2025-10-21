# CloneHelper

为提升工作效率，以及方便部署iOS开发环境、多人协同开发私有组件库Pod，本脚本提供一键克隆全部iOS仓库（大部分仅main分支且为浅克隆，不影响本地磁盘）以及便捷的Pod版本控制功能

![](./src/optimize_map.png)

## 一、使用前提

本脚本基于 Python 3 开发，请确保已在本地环境中安装并使用 Python 3（不支持 Python 2）。为避免依赖冲突，建议在项目根目录下使用**虚拟环境**（推荐使用 `.venv`）进行开发。非开发人员，可通过`pipx`部署为本地python应用包。

- **使用前请关闭私人 VPN 代理。当前版本暂不支持自动切换 VPN 配置。**
- **为保障代码安全，本工具不会对未提交的Pod进行额外操作，使用前一定要保证已经对本地所有存在变更的Pod进行commit。**

### 1. 功能介绍

- **clone_helper**

提供以gitlab-group为单位的批量克隆功能，可选浅克隆与默认分支完整克隆两种模式，[查看使用详情](#1使用说明)

- **pod_switcher**

提供团队内协同开发pod组件时的版本、分支自动翻转的功能，可通过指定的[翻转配置](./pod_switcher/config/switch_config.json)快捷翻转，[查看使用详情](#1-使用说明)

### 2. 环境配置

#### 1.1 创建虚拟环境（可选但推荐）

- 调试开发【开发模式，一般不需要】

```bash
python3 -m venv .venv # 创建虚拟环境
source .venv/bin/activate  # macOS/Linux 应用该环境
.venv\Scripts\activate     # Windows 应用该环境
```

- 全局

```bash
brew install pipx # 安装pipx
pipx ensurepath # 导入环境变量
source ~/.bashrc # 二选一
source ~/.zshrc # 二选一
```

#### 1.2 安装

下面两种安装方式，按需选择

- 安装为工具包[可选推荐]

> 后续可以直接在命令行通过`pod_switcher --help or $支持的其它参数`以及`clone_helper --help or $支持其它参数`进行使用

```bash
# 二选一
pip install -e . # 调试开发安装
pipx install . # 全局安装
```

- 仅安装依赖项[可选]

> 后续直接通过调用入口脚本来进行使用，参考[launch.json](./.vscode/launch.json)

```bash
python3 -m pip install -r requirements.txt
```



### 3. VSCode支持
项目已内置 .vscode/launch.json 配置，支持使用 VSCode 编辑器一键调试和运行。

## 二、一键部署本地仓库

以Gitlab Group为单位，批量拉取Group下的全部仓库

### 1.使用说明

使用本工具前，请根据实际情况传入以下命令行参数：


| 参数名       | 类型           | 是否必填 | 默认值                       | 描述                                                                 |
|--------------|----------------|----------|------------------------------|----------------------------------------------------------------------|
| `--host`     | `str`          | ❎ 可选   | `https://git.bilibili.co`    | GitLab 服务器地址                                                    |
| `--token`    | `str`          | ✅ 必填  | 无                           | GitLab **私人访问令牌**（需具备 `read_repository` 和 `read_api` 权限） |
| `--group`    | `str`          | ✅ 必填  | 无                           | 目标 GitLab Group 路径，例如：`game/mfe/gamesdk/ios`                 |
| `--dest`     | `str`          | ❎ 可选       | `~/bilibili/LocalPods`       | 本地克隆的目标路径                                                  |
| `--auto-clone`    | `flag`（布尔） | ❎ 可选       | `False`                      | 是否跳过确认步骤直接执行克隆操作，添加该参数后将直接执行克隆操作否则将询问确认                                   |
| `--clone`    | `flag`（布尔） | ❎ 可选，与`--clone-shallow`互斥       | `False`                      | 使用默认分支克隆到本地                                   |
| `--clone-shallow`    | `flag`（布尔） | ❎ 可选，与`--clone`互斥       | `True`                      | 浅克隆模式                                   |
| `--flatten`    | `flag`（布尔） | ❎ 可选       | `False`                      | 是否铺平代码仓库                                   |
| `--force-clone`    | `flag`（布尔） | ❎ 可选      | `Fakse`                      | 强制克隆所有仓库，即使本地已存在仓库目录也将重新克隆                                   |
### 2.使用示例

- 通过VSCode调试运行

> 保留了.vscode/launch.json，可直接在该配置文件中的`Clone GitLab Group`项目，修改对应参数并运行

- 查看使用帮助

```bash
clone_helper --help
```

- 分析并直接克隆到本地路径（无需确认）

```bash
clone_helper \
	--token xxxxxx \
	--group game/mfe/gamesdk/ios \
	--dest path/to/your/LocalPods \
	--clone \
  # 按需补充参数指令
```

## 三、私有组件自动翻转

### 1. 使用说明

运行以下命令前，请先准备好本地 Pods 根目录、目标项目的 Podfile 文件，以及翻转配置文件（默认为 `pod_switcher/config/profiles/<profile>.json`，首次运行会自动生成）。

- 本地 Pods 根目录

> 在`一、一键部署本地仓库`脚本中你所传入的`--dest`路径，或其它你自行克隆的本地仓库路径。建议使用前者先将远端Group repos全部进行一遍浅克隆。

- 目标项目的 Podfile 文件

> 即你所需要进行翻转的工程下的 Podfile 文件绝对路径

- 翻转配置文件

> 查看[翻转配置](./pod_switcher/config/switch_config.json)文件，调整该文件的配置，用作脚本运行过程中的翻转操作。


#### 1. Step1 初始化配置项

> 配置项，执行一次即可

| 参数名       | 类型           | 是否必填 | 默认值                       | 描述                                                                 |
|--------------|----------------|----------|------------------------------|----------------------------------------------------------------------|
| `--profile`     | `str`          | ❎ 可选      | 最近一次使用的 profile（默认 `default`）    | 给当前工程取一个别名，不同 profile 会分别保存参数与缓存，便于快速切换                                                  |
| `--list-profiles`     | `flag`（布尔）          | ❎ 可选      | False    | 列出所有已保存的 profile；若在交互式终端中，会支持通过上下方向键选择并按回车直接切换                                                  |
| `--local-pods-root`     | `str`          |  ✅ 首次必填      | 对应 profile 最近一次成功执行时写入的路径（若无则必须传入）    | 包含全部本地Pod的根目录                                                  |
| `--podfile-path`    | `str`          | ✅ 首次必填  | 对应 profile 最近一次成功执行时写入的路径（若无则必须传入）                           | 需要被翻转的目标Podfile绝对路径，建议**首次运行该工具时，该podfile中的依赖项全部为明确的已发布版本依赖**。否则，将无法正确翻转`--config-path`下的`release` 依赖列表 |
| `--config-path`    | `str`          | ❎ 可选  | 未传入时自动生成 `pod_switcher/config/profiles/<profile>.json`                          | 翻转规则配置文件，可针对不同 profile 使用不同路径                |
| `--auto-apply`     | `flag`（布尔）          | ❎ 可选       | 继承 profile 中最近保存的设定       | 显式开启自动应用 Podfile 并执行 `pod install`，并写回 `user_defaults.json`                                                  |
| `--no-auto-apply`     | `flag`（布尔）          | ❎ 可选       | 继承 profile 中最近保存的设定       | 显式关闭自动应用 Podfile 并执行 `pod install`，并写回 `user_defaults.json`                                                  |
| `--clean-cache`     | `flag`（布尔）          | ❎ 可选       | False       | 清理目标 profile 的缓存与配置后退出，通常搭配 `--profile` 使用；若未指定 profile，则清理当前激活的 profile                                                  |
| `--clean-cache-all`     | `flag`（布尔）          | ❎ 可选       | False       | 立即清理所有 profile 的缓存与配置（包含 config/profiles/* 和 cache/*），执行后退出                                                  |

> **提示**：完成一次初始化后，工具会把参数与 `auto_apply` 状态保存到 `pod_switcher/config/user_defaults.json` 的对应 profile 下，缓存内容也会写入 `pod_switcher/cache/<profile_slug>/`。之后只需指定 `--profile`（或直接沿用最近一次 profile）即可切换不同工程。需要完全重置某个工程时，可执行 `pod_switcher --profile <name> --clean-cache`。

#### 2. Step2 执行

 > 按需调用

| 指令            | 描述                                                                 | 示例 |
|--------------|----------------|----------|
| `execute --config`     | 使用`--config-path`翻转配置进行翻转操作，翻转配置可自定义路径   | `pod_switcher execute --config` |
| `execute --remoteize`  | 将指定的 local pods 翻转为 remote pods  | `pod_switcher execute --remoteize GSRouter GSOBaseKit` |
| `execute --remoteize-all`  | 将当前`--podfile-path`中全部的 local pods 翻转为 remote pods | `pod_switcher execute --remoteize-all` |
| `execute --localize`     | 将指定的 remote/release pods 翻转为 local pods | `pod_switcher execute --localize GSRouter GSOBaseKit` |
| `execute --localize-all`   | 将当前`--podfile-path`中的所有 remote pods 翻转为 local pods | `pod_switcher execute --localize-all` |
| `execute --release`   | 将指定的 remote pods 进行发布，并翻转为 release pods | `pod_switcher execute --release GSORouter GSOBaseKit` |
| `execute --release-all`     | 将当前`--podfile-path`中的所有 local/remote pods 进行发布并翻转为 release pods | `pod_switcher execute --release-all` |
| `execute --release-version` | 指定版本发布，参数格式 `PodA=1.4.6` | `pod_switcher execute --release-version PodA=1.4.6 PodB=2.2.10` |
| `execute --revert-version` | 撤回指定版本，参数格式 `PodA=1.4.6` | `pod_switcher execute --revert-version PodA=1.4.6` |

- 发布类指令补充说明：
  - `--release`、`--release-all`、`--release-version`、`--revert-version` 互斥，请一次仅选择一种模式。
  - `--release-version` 会以参数中指定的版本号进行发布；未指定的 Pod 将不会被发布。
  - 执行 `--release` 会在发布前自动执行 `pod cache clean <PodName> --all`；执行 `--release-all` 会先执行一次 `pod cache clean --all`。
  - 当同时发布多个 Pod 时，工具会按最多 3 个一组在系统 Terminal 中打开独立窗口执行发布流程，本终端保留进度条用于监控；若只发布单个 Pod，则在当前窗口直接执行，不再显示进度条。
  - `--revert-version` 会安全地回滚指定版本：重置组件仓库到上一版本、删除远端 tag，并清理私有 spec 仓库中对应的版本目录；如发现历史记录不满足要求则自动中止以避免误操作。

### 2. 使用示例

- 通过VSCode调试运行

> 保留了.vscode/launch.json，可直接在该配置文件中的`PodSwitcher`项目，修改对应参数并运行

- 查看使用帮助

```bash
pod_switcher --help
pod_switcher execute --help
```

- 列出已保存的 profile

```bash
pod_switcher --list-profiles
```

- 仅切换/更新某个 profile 的默认参数（不会执行翻转）

```bash
pod_switcher \
    --profile GameSDK \
    --local-pods-root /path/to/your/LocalPodsRoot \
    --podfile-path /path/to/your/Podfile
```

- 清理指定 profile 的缓存与配置（不会执行翻转）

```bash
pod_switcher --profile GameSDK --clean-cache
```

- 一键清理所有 profile（不会执行翻转）

```bash
pod_switcher --clean-cache-all
```

- 将全部远端依赖项翻转为本地依赖

```bash
pod_switcher \
  --profile GameSDK \
  execute --localize-all
```

- 将全部本地依赖翻转为远端依赖

```bash
pod_switcher \
  --profile GameSDK \
  execute --remoteize-all
```

- 单独将某些 Pods 翻转为本地依赖

```bash
pod_switcher \
  --profile GameSDK \
  execute --localize PodA PodB
```

- 单独将某些 Pods 进行发布

```bash
pod_switcher \
  --profile GameSDK \
  execute --release PodA PodB
```

- 指定版本发布

```bash
pod_switcher \
  --profile GameSDK \
  execute --release-version PodA=1.4.6 PodB=2.2.10
```

- 撤回指定版本

```bash
pod_switcher \
  --profile GameSDK \
  execute --revert-version PodA=1.4.6 PodB=2.2.10
```

- 使用独立的 翻转配置 文件进行翻转

```bash
pod_switcher \
  --profile GameSDK \
  execute --config
```

## 四、全流程使用范例

- 安装部署

```bash
# 克隆工具
git clone -b master git@git.bilibili.co:game/mfe/sdk/clonehelper.git
cd ./clonehelper
# 创建python虚拟环境
python3 -m venv .venv
source .venv/bin/activate
# 安装CloneHelper工具
brew install pipx
pipx ensurepath
source ~/.zshrc # 或 source ~/.bashrc
pipx install . # 或 pipx install -e .
```

- 以Group为单位浅克隆全部的远端仓库

```bash
clone_helper \
	--token $Git Lab私人令牌 \
	--group game/mfe/gamesdk/ios \
	--dest ~/bilibili/LocalPods \
	--clone
```
![](./src/clone_helper.png)

- 首次执行，写入缓存

```bash
pod_switcher --local-pods-root path/to/your/local_pods_root  --podfile-path path/to/your/podfile
```

- 将 Podfile 中的远端依赖翻转为本地依赖

```bash
pod_switcher \
	execute --localize-all
```

![](./src/pod_switcher_step1.png)

> 单独翻转某些 Pods 为本地依赖

```bash
pod_switcher \
  execute --localize PodA PodB
```

> 将所有的本地 Pods 依赖翻转为远端依赖

```bash
pod_switcher \
  execute --remoteize-all
```

![](./src/pod_switcher_step2.png)

```bash
pod_switcher \
  execute --revert-version PodA=VersionA
```

![](./src/revert_test_original.png)
![](./src/revert_test_revert_1.1.2.png)