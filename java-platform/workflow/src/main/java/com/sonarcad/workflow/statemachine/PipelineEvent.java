package com.sonarcad.workflow.statemachine;

/**
 * 编排事件。
 * 状态机事件：START/PAUSE/RESUME/COMPLETE/FAIL（审阅关 PAUSE 语义阶段 2 接入）；
 * RETRY（阶段 5 验收反馈接入）：失败会话按 current_stage 重新派发，failed → running。
 * STAGE_DONE：A1–A4 完成事件绑定产出阶段和版本，续派一棒或暂停到人工审阅。A5 完成发 COMPLETE。
 */
public enum PipelineEvent { START, PAUSE, RESUME, COMPLETE, FAIL, RETRY, STAGE_DONE }
