package com.sonarcad.workflow.web;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import com.fasterxml.jackson.databind.ObjectMapper;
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
class DesignerPreferencesTempPgTest {
    @Test
    void persistIsolateAndRejectStaleWrites() throws Exception {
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
            var migration = Files.readString(Path.of("../biz/src/main/resources/db/migration/V25__designer_preferences.sql"));
            db.execute(migration.replace("CREATE TABLE ", "CREATE TEMP TABLE "));
            var api = new DesignerPreferencesController(db);
            String a = UUID.randomUUID().toString(), b = UUID.randomUUID().toString();
            db.update("INSERT INTO users VALUES (?::uuid),(?::uuid)", a, b);
            var defaults = api.load(a).data();
            assertEquals(0, defaults.version());
            var body = new ObjectMapper().createObjectNode().put("version", 0).put("reportFormat", "docx")
                    .put("expandEvidence", true).put("expandTrace", false);
            var first = api.save(a, body).data();
            assertEquals(new DesignerPreferencesController.Settings("docx", true, false, 1), first);
            assertEquals(first, api.load(a.replace("-","")).data());
            assertEquals(defaults, api.load(b).data());
            assertEquals(409, assertThrows(ResponseStatusException.class, () -> api.save(a, body)).getStatusCode().value());
            body.put("version", 1).put("expandTrace", true);
            assertEquals(409, assertThrows(ResponseStatusException.class, () -> api.save(b, body)).getStatusCode().value());
            assertEquals(2, api.save(a, body).data().version());
            assertEquals(409, assertThrows(ResponseStatusException.class, () -> api.save(a, body)).getStatusCode().value());
            assertTrue(api.load(a).data().expandTrace());
            db.update("DELETE FROM users WHERE id=?::uuid", a);
            assertEquals(0, db.queryForObject("SELECT count(*) FROM design_user_preferences", Integer.class));
            conn.rollback();
        }
    }
}
