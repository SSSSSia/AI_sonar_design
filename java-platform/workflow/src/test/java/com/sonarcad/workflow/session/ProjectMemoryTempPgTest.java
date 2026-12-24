package com.sonarcad.workflow.session;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.web.server.ResponseStatusException;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.DriverManager;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;

/** Local only. No application tables in search_path, no changes outside this connection. */
@EnabledIfEnvironmentVariable(named = "SONAR_CHECK_TEMP_PG", matches = "1")
class ProjectMemoryTempPgTest {
    @Test
    void saveReplaceForgetAndInvalidate() throws Exception {
        var env = System.getenv();
        String host = env.getOrDefault("POSTGRES_HOST", "localhost");
        assertTrue(Set.of("127.0.0.1", "localhost").contains(host));
        String port = env.getOrDefault("POSTGRES_PORT", "5432");
        String database = env.getOrDefault("POSTGRES_DB", "sonarcad");
        assertTrue(port.matches("[0-9]{1,5}") && database.matches("[a-zA-Z0-9_-]+"));
        String url = "jdbc:postgresql://" + host + ":" + port + "/" + database + "?stringtype=unspecified";
        try (var conn = DriverManager.getConnection(url, env.getOrDefault("POSTGRES_USER","sonarcad"),
                env.get("POSTGRES_PASSWORD"))) {
            conn.setAutoCommit(false);
            JdbcTemplate db = new JdbcTemplate(new SingleConnectionDataSource(conn, true));
            db.execute("SET LOCAL search_path = pg_temp, pg_catalog");
            db.execute("SET LOCAL statement_timeout = '5s'");
            db.execute("CREATE TEMP TABLE users(id uuid PRIMARY KEY)");
            db.execute("CREATE TEMP TABLE projects(id uuid PRIMARY KEY, status text)");
            db.execute("CREATE TEMP TABLE design_sessions(id uuid PRIMARY KEY, project_id uuid, title text)");
            db.execute("CREATE TEMP TABLE ir_snapshots(id uuid PRIMARY KEY, session_id uuid, ir_type text, " +
                       "version int, content jsonb, invalidated_at timestamptz)");
            db.execute("CREATE TEMP TABLE review_records(id uuid PRIMARY KEY, session_id uuid, gate text, " +
                       "decision text, metadata jsonb, decided_at timestamptz DEFAULT now())");
            String migration = Files.readString(Path.of("../biz/src/main/resources/db/migration/V23__design_parameter_memories.sql"));
            db.execute(migration.replace("CREATE TABLE design_parameter_memories", "CREATE TEMP TABLE design_parameter_memories"));
            UUID user = UUID.randomUUID(), other = UUID.randomUUID(), project = UUID.randomUUID();
            UUID session = UUID.randomUUID(), snapshot = UUID.randomUUID();
            db.update("INSERT INTO users VALUES (?), (?)", user, other);
            db.update("INSERT INTO projects VALUES (?, 'active')", project);
            db.update("INSERT INTO design_sessions VALUES (?, ?, 'demo')", session, project);
            db.update("INSERT INTO ir_snapshots VALUES (?, ?, 'IR2', 1, ?::jsonb, null)", snapshot, session, """
                    {"device_type":"侧扫声呐拖鱼","parameters":[
                       {"name":"阵元间距","value":25.0,"unit":"mm","id":"P-001",
                        "source_type":"estimated","source_ref":"IR1.objectives"},
                       {"name":"主体半径","value":10,"unit":"cm","id":"P-002",
                        "source_type":"estimated","source_ref":"IR1.objectives"},
                       {"name":"主体耐压段长度","value":1.2,"unit":"m","id":"P-003",
                        "source_type":"estimated","source_ref":"IR1.objectives"}]}
                    """);
            String content = db.queryForObject("SELECT content::text FROM ir_snapshots", String.class);
            String metadata = """
                    {"snapshot_combo":{"IR2":{"snapshot_id":"%s","version":1,"valid":true,"content_sha256":"%s"}},
                     "combo_policy":{"ir4_overall":"pass","exception":null}}
                    """.formatted(snapshot, ReviewService.sha256Hex(content));
            db.update("INSERT INTO review_records VALUES (gen_random_uuid(), ?, 'gate2', 'approved', ?::jsonb, now())",
                    session, metadata);
            var service = new ProjectMemoryService(new ProjectMemoryStore(db), null, null);
            String p = project.toString(), s = session.toString(), u = user.toString();
            var initial = new ProjectMemoryService.Save(p, s, 1, "P-001", null);
            var first = service.save(initial, u, true);
            assertEquals("25", first.value());
            // 在已有记录的 V23 临时表上升级，验证原引用保留、新键可用、未知键仍被拒绝。
            db.execute(Files.readString(Path.of("../biz/src/main/resources/db/migration/V24__towfish_parameter_memories.sql")));
            assertEquals(first, service.list(p, u, true).get(0));
            var radius = service.save(new ProjectMemoryService.Save(p, s, 1, "P-002", null), u, true);
            var length = service.save(new ProjectMemoryService.Save(p, s, 1, "P-003", null), u, true);
            assertEquals("hull_radius", radius.key());
            assertEquals("hull_length", length.key());
            assertEquals(3, service.list(p, u, true).size());
            if ("1".equals(env.get("SONAR_CHECK_MEMORY_HANDOFF"))) {
                checkPythonHandoff(db, p, u, radius);
            }
            var beforeInvalid = conn.setSavepoint();
            assertThrows(DataIntegrityViolationException.class, () ->
                    db.update("UPDATE design_parameter_memories SET memory_key='unknown' WHERE id=?::uuid", radius.id()));
            conn.rollback(beforeInvalid);
            service.forget(p, radius.id(), u, true);
            service.forget(p, length.id(), u, true);
            assertEquals(first, service.list(p, u, true).get(0));
            assertTrue(service.list(p, other.toString(), true).isEmpty());
            assertThrows(ResponseStatusException.class, () -> service.save(initial, u, true));
            var replaced = service.save(new ProjectMemoryService.Save(p, s, 1, "P-001", first.id()), u, true);
            assertNotEquals(first.id(), replaced.id());
            assertThrows(ResponseStatusException.class, () -> service.forget(p, first.id(), u, true));
            service.forget(p, replaced.id(), u, true);
            assertTrue(service.list(p, u, true).isEmpty());
            service.save(initial, u, true);
            db.update("UPDATE ir_snapshots SET invalidated_at=now() WHERE id=?", snapshot);
            assertTrue(service.list(p, u, true).isEmpty());
            db.update("DELETE FROM design_sessions WHERE id=?", session);
            assertEquals(0, db.queryForObject("SELECT count(*) FROM design_parameter_memories", Integer.class));
            conn.rollback();
        }
    }

    /** PostgreSQL approved source -> Java IR0 -> real Python adapters with deterministic responses. */
    private void checkPythonHandoff(JdbcTemplate db, String project, String user,
                                    ProjectMemoryService.Memory radius) throws Exception {
        var snapshots = org.mockito.Mockito.mock(IrSnapshotMapper.class);
        var sessions = new SessionService(org.mockito.Mockito.mock(DesignSessionMapper.class), snapshots,
                null, null, null, null, null, null, null);
        var reader = new ProjectMemoryService(new ProjectMemoryStore(db), null, sessions);
        reader.createSession(project, "handoff", "侧扫声呐拖鱼，主体半径改为 120 mm。", null, null,
                user, true, java.util.List.of(radius.id()));
        var capture = org.mockito.ArgumentCaptor.forClass(IrSnapshotEntity.class);
        org.mockito.Mockito.verify(snapshots).insert(capture.capture());
        String json = capture.getValue().getContent();
        var worker = new ProcessBuilder("python", "-B", "-X", "utf8", "-m", "agent_eval.memory_replay",
                "--handoff-stdin").directory(Path.of("../../py-engine").toFile()).redirectErrorStream(true);
        var config = worker.environment();
        config.put("DATABASE_URL", "postgresql://offline:offline@127.0.0.1:1/offline");
        config.put("REDIS_URL", "redis://127.0.0.1:1/0");
        config.put("SONAR_CONTEXT_TOKENS", "32768");
        config.put("OPENBLAS_NUM_THREADS", "1");
        config.put("HF_HUB_OFFLINE", "1");
        config.keySet().removeIf(k -> k.startsWith("POSTGRES_") || k.endsWith("_API_KEY") || k.endsWith("_PASSWORD"));
        var process = worker.start();
        try {
            try (var input = process.getOutputStream()) {
                input.write(json.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            }
            assertTrue(process.waitFor(50, java.util.concurrent.TimeUnit.SECONDS));
            var output = new String(process.getInputStream().readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
            assertEquals(0, process.exitValue(), output);
            assertTrue(output.contains("HANDOFF 10 cm -> 120 mm"), output);
            System.out.println("HANDOFF 10 cm -> 120 mm (project reference / current input / CAD)");
        } finally {
            if (process.isAlive()) process.destroyForcibly();
        }
    }
}
