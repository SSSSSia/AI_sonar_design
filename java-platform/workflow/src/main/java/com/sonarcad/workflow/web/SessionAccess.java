package com.sonarcad.workflow.web;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.core.Authentication;
import org.springframework.stereotype.Component;

/** Retain role checks at the HTTP method and check ownership of the actual resource here. */
@Component("sessionAccess")
public class SessionAccess {
    private final JdbcTemplate db;
    public SessionAccess(JdbcTemplate db) { this.db = db; }

    public boolean canRead(Authentication auth, String sid) {
        if (!validSubject(auth) || sid == null) return false;
        return Boolean.TRUE.equals(db.queryForObject(
            "SELECT can_read_design(?::uuid,?::text)", Boolean.class,auth.getName(),sid));
    }

    public boolean canReadTrace(Authentication auth, String traceId) {
        if (!validSubject(auth) || traceId == null) return false;
        return Boolean.TRUE.equals(db.queryForObject("""
            SELECT count(DISTINCT session_id)=1 AND bool_and(can_read_design(?::uuid,session_id::text))
            FROM traceability_chain WHERE trace_id=?
            """,Boolean.class, auth.getName(),traceId));
    }

    private static boolean validSubject(Authentication auth) {
        return auth != null && auth.isAuthenticated() && auth.getName() != null
            && auth.getName().matches("[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}");
    }
}
