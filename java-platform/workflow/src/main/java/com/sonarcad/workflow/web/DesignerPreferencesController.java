package com.sonarcad.workflow.web;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

import java.util.List;
import java.util.Set;
import java.util.UUID;

/** Per-account presentation only. The gateway supplies identity, the client cannot select an owner. */
@RestController
@RequestMapping("/api/v1/workflow/preferences")
@PreAuthorize("isAuthenticated()")
public class DesignerPreferencesController {
    private final JdbcTemplate db;
    public DesignerPreferencesController(JdbcTemplate db) { this.db = db; }

    public record Settings(String reportFormat, boolean expandEvidence, boolean expandTrace, long version) {}
    private static final Settings DEFAULTS = new Settings("pdf", false, false, 0);
    private static final String FIELDS = "report_format, expand_evidence, expand_trace, version";
    private static final RowMapper<Settings> ROW = (rs, index) ->
            new Settings(rs.getString(1), rs.getBoolean(2), rs.getBoolean(3), rs.getLong(4));

    private static UUID owner(String user) {
        if (user != null && user.matches("[0-9a-fA-F]{32}")) {
            user = user.replaceFirst("(.{8})(.{4})(.{4})(.{4})(.{12})", "$1-$2-$3-$4-$5");
        }
        try {
            if (user != null && user.length() == 36) return UUID.fromString(user);
        } catch (IllegalArgumentException ignored) { }
        throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "登录身份无效");
    }

    @GetMapping
    public ApiResponse<Settings> load(@RequestHeader(value="X-User-Id", required=false) String user) {
        var items = db.query("SELECT " + FIELDS + " FROM design_user_preferences WHERE user_id = ?", ROW, owner(user));
        return ApiResponse.ok(items.isEmpty() ? DEFAULTS : items.get(0));
    }

    @PostMapping
    public ApiResponse<Settings> save(@RequestHeader(value="X-User-Id", required=false) String user,
                                      @RequestBody(required=false) JsonNode body) {
        UUID id = owner(user);
        if (body == null || !body.isObject() || body.size() != 4
                || !Set.of("pdf","docx").contains(body.path("reportFormat").asText(""))
                || !body.path("expandEvidence").isBoolean() || !body.path("expandTrace").isBoolean()
                || !body.path("version").isIntegralNumber() || !body.path("version").canConvertToLong()
                || body.path("version").asLong() < 0) {
            throw new IllegalArgumentException("仅支持报告格式、依据展开、过程展开及当前版本");
        }
        String format = body.get("reportFormat").textValue();
        boolean evidence = body.get("expandEvidence").booleanValue(), trace = body.get("expandTrace").booleanValue();
        long version = body.get("version").longValue();
        List<Settings> result = version == 0
                ? db.query("""
                    INSERT INTO design_user_preferences(user_id,report_format,expand_evidence,expand_trace,version)
                    VALUES (?,?,?,?,1) ON CONFLICT (user_id) DO NOTHING RETURNING
                    """ + FIELDS, ROW, id, format, evidence, trace)
                : db.query("""
                    UPDATE design_user_preferences SET report_format=?, expand_evidence=?, expand_trace=?,
                        version=version+1, updated_at=now() WHERE user_id=? AND version=? RETURNING
                    """ + FIELDS, ROW, format, evidence, trace, id, version);
        if (result.isEmpty()) throw new ResponseStatusException(HttpStatus.CONFLICT, "偏好已更新，请重新加载后再保存");
        return ApiResponse.ok(result.get(0));
    }
}
