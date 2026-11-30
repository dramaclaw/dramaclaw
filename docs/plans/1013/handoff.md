# 画布工作流恢复交接

跟踪 PR 为 [dramaclaw#1014](https://github.com/dramaclaw/dramaclaw/pull/1014)。队列为 dramaclaw/dramaclaw#1013，领取人为 `#1013 coord`。根支 `fix/workflow-recovery-1013` 以 `main` 为目标，开工基线为 `1ac57556d00b5a040297760961623b19368daa59`。实现和本支台账分别由实施者与协调者维护。

## 恢复步骤

1. 读取母 issue、验收约定评论和该分支的跟踪 PR。
2. 比对远端 HEAD、台账与工作区变化，按 units.tsv 的依赖继续当前单元。
3. 核对 verification.tsv 所列命令及对应版本，在恢复、并发结算和日志隐私场景取得证据后更新 PR。
