package com.sonarcad.workflow.session;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

@Mapper
public interface IrSnapshotMapper extends BaseMapper<IrSnapshotEntity> {

    @Select("SELECT COALESCE(MAX(version), 0) FROM ir_snapshots WHERE session_id = #{sessionId} AND ir_type = #{irType}")
    int nextVersion(@Param("sessionId") String sessionId, @Param("irType") String irType);

    // 先取各类型最高版本，再检查失效标记。不读取候选文档和 CAD 脚本，也不退回旧版本。
    @Select("""
        SELECT DISTINCT ON (ir_type) id::text AS id, ir_type AS "irType", version,
               created_at AS "createdAt", created_by AS "createdBy", invalidated_at AS "invalidatedAt"
        FROM ir_snapshots WHERE session_id = #{sid}::uuid
        ORDER BY ir_type, version DESC
        """)
    List<IrSnapshotEntity> latestHeads(@Param("sid") String sid);

    @Select("""
        SELECT EXISTS (
          SELECT 1 FROM (
            SELECT gate, ir_snapshot_id, decision, annotations FROM review_records
            WHERE session_id = #{sid}::uuid AND gate IN ('gate1','gate2')
            ORDER BY decided_at DESC, id DESC LIMIT 1
          ) r WHERE (r.gate = 'gate1' AND r.decision = 'approved' AND r.ir_snapshot_id = #{ir2Id}::uuid)
                OR (r.gate = 'gate2' AND r.decision = 'rejected'
                    AND r.annotations->>'rework_stage' = 'A3'
                    AND replace(r.annotations->>'input_snapshot_id','-','') = replace(#{ir2Id}::text,'-',''))
        )
        """)
    boolean authorizedModelInput(@Param("sid") String sid, @Param("ir2Id") String ir2Id);

    @Select("""
        SELECT EXISTS (SELECT 1 FROM (
            SELECT decision, metadata FROM review_records WHERE session_id=#{sid}::uuid AND gate='gate2'
            ORDER BY decided_at DESC,id DESC LIMIT 1
        ) r WHERE r.decision='approved'
            AND (r.metadata#>>'{snapshot_combo,IR2,snapshot_id}')::uuid=#{scheme}::uuid
            AND (r.metadata#>>'{snapshot_combo,IR3,snapshot_id}')::uuid=#{model}::uuid
            AND (r.metadata#>>'{snapshot_combo,IR4,snapshot_id}')::uuid=#{validation}::uuid)
        """)
    boolean approvedDelivery(@Param("sid") String sid, @Param("scheme") String scheme,
        @Param("model") String model, @Param("validation") String validation);

    /** 下游失效（T2.2，A-12）：只标 invalidated_at 元数据，内容不可变。 */
    @Update("<script>"
            + "UPDATE ir_snapshots SET invalidated_at = now() "
            + "WHERE session_id = #{sessionId} AND invalidated_at IS NULL "
            + "AND ir_type IN "
            + "<foreach collection='irTypes' item='t' open='(' separator=',' close=')'>#{t}</foreach>"
            + "</script>")
    int markInvalidated(@Param("sessionId") String sessionId, @Param("irTypes") List<String> irTypes);
}
