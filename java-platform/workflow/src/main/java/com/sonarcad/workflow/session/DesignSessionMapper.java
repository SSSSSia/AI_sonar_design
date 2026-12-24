package com.sonarcad.workflow.session;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface DesignSessionMapper extends BaseMapper<DesignSessionEntity> {
    // 与需求修订、返工写入采用同一加锁顺序：先会话，后快照。
    @org.apache.ibatis.annotations.Select("SELECT id::text FROM design_sessions WHERE id=#{sid} FOR UPDATE")
    String lockForDecision(@org.apache.ibatis.annotations.Param("sid") String sid);

    // 失败后重试沿用原裁决。仅重派无有效输出且上游版本仍相符的最近一次返工。
    @org.apache.ibatis.annotations.Select("""
        SELECT r.id::text FROM (
          SELECT * FROM review_records WHERE session_id=#{sid} AND gate IN ('gate1','gate2')
          ORDER BY decided_at DESC, id DESC LIMIT 1
        ) r WHERE r.decision='rejected' AND r.annotations->>'rework_stage'=#{stage}
          AND replace(r.annotations->>'input_snapshot_id','-','')=(
            SELECT replace(id::text,'-','') FROM ir_snapshots WHERE session_id=#{sid}
            AND ir_type=#{inputType} AND invalidated_at IS NULL ORDER BY version DESC LIMIT 1)
          AND NOT EXISTS (SELECT 1 FROM ir_snapshots WHERE session_id=#{sid}
            AND ir_type=#{outputType} AND invalidated_at IS NULL)
        """)
    String pendingRework(@org.apache.ibatis.annotations.Param("sid") String sid,
                         @org.apache.ibatis.annotations.Param("stage") String stage,
                         @org.apache.ibatis.annotations.Param("inputType") String inputType,
                         @org.apache.ibatis.annotations.Param("outputType") String outputType);
}
