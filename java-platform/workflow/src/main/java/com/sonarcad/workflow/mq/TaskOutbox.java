package com.sonarcad.workflow.mq;

import java.util.List;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;

/** One database transaction with the state change. Broker I/O happens after commit. */
@Repository
public class TaskOutbox {
    public record Job(String id, String sid, String stage, String input, String ir2, String review, int attempt) {}
    private final JdbcTemplate db;

    public TaskOutbox(JdbcTemplate db) { this.db = db; }

    @Transactional(propagation = Propagation.MANDATORY)
    public void enqueue(String sid, String stage, String reviewId) {
        if (stage == null || !stage.matches("A[1-5]")) throw new IllegalArgumentException("未知任务阶段");
        int n = stage.charAt(1) - '0';
        int written = db.update("""
            INSERT INTO workflow_outbox(id,session_id,stage,input_id,ir2_id,review_id)
            SELECT ?, h.session_id, ?, h.id,
                CASE WHEN ? = 4 THEN (SELECT id FROM ir_snapshots WHERE session_id=h.session_id
                     AND ir_type='IR2' AND invalidated_at IS NULL ORDER BY version DESC LIMIT 1) END,
                ?::uuid
            FROM (SELECT id,session_id,invalidated_at FROM ir_snapshots
                  WHERE session_id=?::uuid AND ir_type=? ORDER BY version DESC LIMIT 1) h
            WHERE h.invalidated_at IS NULL
            """, UUID.randomUUID(), stage, n, reviewId, sid, "IR" + (n - 1));
        if (written != 1) throw new ResponseStatusException(HttpStatus.CONFLICT, stage + " 缺少有效输入，未派发");
    }

    // Claim one at a time. On process death the lease expires and the same task id is used.
    public List<Job> claim() {
        return db.query("""
            WITH ready AS (
              SELECT id FROM workflow_outbox WHERE sent_at IS NULL AND next_attempt_at<=now()
              ORDER BY next_attempt_at,created_at LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE workflow_outbox w SET next_attempt_at=clock_timestamp()+interval '60 seconds',
                attempts=w.attempts+1 FROM ready WHERE w.id=ready.id
            RETURNING w.id,w.session_id,w.stage,w.input_id,w.ir2_id,w.review_id,w.attempts
            """, (rs,i) -> new Job(rs.getString(1),rs.getString(2),rs.getString(3),rs.getString(4),
                                     rs.getString(5),rs.getString(6),rs.getInt(7)));
    }

    public void finish(Job job) {
        db.update("UPDATE workflow_outbox SET sent_at=clock_timestamp(),last_error=NULL " +
            "WHERE id=?::uuid AND attempts=? AND sent_at IS NULL", job.id(), job.attempt());
    }

    public void defer(Job job, String kind) {
        db.update("""
            UPDATE workflow_outbox SET last_error=?,next_attempt_at=clock_timestamp()
            + make_interval(secs=>least(300, power(2,least(attempts,9))::integer))
            WHERE id=?::uuid AND attempts=? AND sent_at IS NULL
            """, kind, job.id(), job.attempt());
    }
}
