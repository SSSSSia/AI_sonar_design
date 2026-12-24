package com.sonarcad.workflow.session;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

@Repository
class ProjectMemoryStore {
    record Scope(UUID user, UUID project) {}
    record Source(String session, String title, String snapshot, int version,
                  String content, String review, String metadata) {}
    record Slot(String id, String key, String session, String snapshot, String review,
                String param, String updatedAt) {}

    private final JdbcTemplate db;

    ProjectMemoryStore(JdbcTemplate db) {
        this.db = db;
    }

    boolean active(Scope scope) {
        return !db.queryForList("SELECT id FROM projects WHERE id=? AND status='active' FOR SHARE",
                UUID.class, scope.project()).isEmpty();
    }

    // 先取最新记录，再校验批准和失效状态。新版被撤销或拒绝时，绝不能回退到早先的批准。
    Source source(Scope scope, String session) {
        return db.query("""
                SELECT s.id, s.title, i.id, i.version, i.content::text, r.id, r.metadata::text
                FROM design_sessions s
                JOIN ir_snapshots i ON i.id = (
                    SELECT id FROM ir_snapshots WHERE session_id=s.id AND ir_type='IR2'
                    ORDER BY version DESC LIMIT 1)
                JOIN review_records r ON r.id = (
                    SELECT id FROM review_records WHERE session_id=s.id AND gate='gate2'
                    ORDER BY decided_at DESC, id DESC LIMIT 1)
                WHERE s.project_id=? AND s.id=?::uuid AND i.invalidated_at IS NULL
                  AND r.decision='approved' AND r.metadata IS NOT NULL
                FOR SHARE OF s, i, r
                """, (rs, n) -> new Source(rs.getString(1), rs.getString(2), rs.getString(3),
                        rs.getInt(4), rs.getString(5), rs.getString(6), rs.getString(7)),
                scope.project(), session).stream().findFirst().orElse(null);
    }

    // 每个用户每个项目最多五个槽位。新会话固化 IR0 之前持共享锁，替换时只锁对应槽位。
    List<Slot> slots(Scope scope, String key) {
        String sql = """
                SELECT id, memory_key, source_session_id, snapshot_id, review_id, param_id, updated_at
                FROM design_parameter_memories WHERE user_id=? AND project_id=?
                """;
        return db.query(sql + (key == null ? "ORDER BY memory_key FOR SHARE" : "AND memory_key=? FOR UPDATE"),
                (rs, n) -> new Slot(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6), rs.getObject(7, OffsetDateTime.class).toString()),
                key == null ? new Object[]{scope.user(), scope.project()} : new Object[]{scope.user(), scope.project(), key});
    }

    boolean remove(Scope scope, String id) {
        return db.update("DELETE FROM design_parameter_memories WHERE user_id=? AND project_id=? AND id=?::uuid",
                scope.user(), scope.project(), id) == 1;
    }

    // 新 ID 即新修订号。并发首次保存由唯一键裁决，冲突不覆盖。
    Slot insert(Scope scope, Source source, String key, String param) {
        return db.query("""
                INSERT INTO design_parameter_memories(user_id, project_id, memory_key, source_session_id,
                                                       snapshot_id, review_id, param_id)
                VALUES (?,?,?,?::uuid,?::uuid,?::uuid,?)
                ON CONFLICT (user_id, project_id, memory_key) DO NOTHING
                RETURNING id, updated_at
                """, (rs, n) -> new Slot(rs.getString(1), key, source.session(), source.snapshot(),
                        source.review(), param, rs.getObject(2, OffsetDateTime.class).toString()),
                scope.user(), scope.project(), key, source.session(), source.snapshot(), source.review(), param)
                .stream().findFirst().orElse(null);
    }
}
