# 更新日志

## 1.0.0 - 2025/10/20

- 新增`release-worker`，支持独立进程批量发布pods
- 新增`--release-version`，支持发布游离版本的pod
  - 如目前版本为1.1.9，`--release`会检索目前最新的版本为当前提交的父提交后自动发布为1.1.10，否则不支持发布。使用该指令可独立于1.1.9/1.1.8直接发布为指定版本）
- 新增版本回滚能力
  - `--revert-version`，分析目标版本，选择合适的回滚/重置策略，将目标版本撤回（将对目标版本的提交进行变更）
  - `--revert-version-simple`，分析目标版本，仅删除`tag`与`pod spec repo`对应的版本记录（不对目标版本的提交进行变更）
- 新增多工程切换能力
  - 通过`--profile ProjectAlias`进行区分，默认使用上次使用的工程
  - 通过`--list-profiles`查看已分析的工程并切换工作目录
- 新增缓存清理能力
  - `--clean-cache --profile ProjectAlias`， 清理`ProjectAlias`缓存
  - `--clean-cache-all`，清理全部缓存
- 详见`README.md`