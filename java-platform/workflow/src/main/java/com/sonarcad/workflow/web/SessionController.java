package com.sonarcad.workflow.web;

import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.sonarcad.workflow.audit.AuditRecorder;
import com.sonarcad.workflow.session.DesignSessionEntity;
import com.sonarcad.workflow.session.ProjectMemoryService;
import com.sonarcad.workflow.session.ProjectVisibilityMapper;
import com.sonarcad.workflow.session.SessionCleanupService;
import com.sonarcad.workflow.session.SessionService;
import com.sonarcad.workflow.statemachine.PipelineEvent;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

/**
 * 会话端点（PHASE-001 §3.1，宪法 §5.4 基线）：
 *   POST /api/v1/workflow/sessions                     创建（pending）
 *   GET  /api/v1/workflow/sessions?projectId=&page=     分页
 *   GET  /api/v1/workflow/sessions/{id}
 *   GET  /api/v1/workflow/sessions/{id}/allowed-events  可触发事件自省
 *   POST /api/v1/workflow/sessions/{id}/events          事件驱动转移（非法 409）
 * T13.1：创建/删除（含批量）落审计（§9.4；会话事件与裁决留痕由既有表承担，见任务书 §2.1）。
 */
@RestController
@RequestMapping("/api/v1/workflow/sessions")
public class SessionController {

    private final SessionService sessionService;
    private final SessionCleanupService cleanupService;
    private final AuditRecorder auditRecorder;
    private final ProjectVisibilityMapper visibilityMapper;
    private final ProjectMemoryService memories;

    public SessionController(SessionService sessionService, SessionCleanupService cleanupService,
                             AuditRecorder auditRecorder, ProjectVisibilityMapper visibilityMapper,
                             ProjectMemoryService memories) {
        this.sessionService = sessionService;
        this.cleanupService = cleanupService;
        this.auditRecorder = auditRecorder;
        this.visibilityMapper = visibilityMapper;
        this.memories = memories;
    }

    static boolean isAdmin(String roles) {
        if (roles == null) return false;
        for (String r : roles.split(",")) {
            if ("admin".equals(r.trim())) return true;
        }
        return false;
    }

    /** kbIds 可选（PHASE-006 会话选库；null/空 = Agent 自主决策模式）。attachments 可选（T18.5 参考图片引用，≤3）。 */
    public record CreateSessionRequest(String projectId, String title, String requirement,
                                       java.util.List<String> kbIds,
                                       List<com.sonarcad.workflow.session.AttachmentRef> attachments,
                                       List<String> memoryIds) {}

    @PostMapping
    @PreAuthorize("hasAnyRole('admin','designer')")
    public ApiResponse<DesignSessionEntity> create(@RequestBody CreateSessionRequest req,
                                                   @RequestHeader(value = "X-User-Id", required = false) String userId,
                                                   @RequestHeader(value = "X-User-Roles", required = false) String roles,
                                                   jakarta.servlet.http.HttpServletRequest request) {
        if (req.projectId() == null || req.projectId().isBlank()) {
            throw new IllegalArgumentException("projectId 不能为空");
        }
        // T13.4「本人项目」：非 admin 须为该项目 owner/成员才可建会话（404 口径同 biz）
        if (!isAdmin(roles) && !visibilityMapper.canSeeProject(req.projectId(), userId)) {
            throw new org.springframework.web.server.ResponseStatusException(
                    org.springframework.http.HttpStatus.NOT_FOUND, "项目不存在: " + req.projectId());
        }
        // 标题非空 + ≤20 字（2026-09-24 用户要求；前端 Input maxLength 同校验，此处权威）
        if (req.title() == null || req.title().isBlank()) {
            throw new IllegalArgumentException("会话标题不能为空");
        }
        if (req.title().length() > 20) {
            throw new IllegalArgumentException("会话标题不能超过 20 字");
        }
        // T18.5（ADR-017）：参考图片引用白名单校验——bucket 限 session-attachments、
        // object_key 限内容寻址形态（防注入任意桶/键；数量 ≤3 对齐 ir0.schema maxItems）
        if (req.attachments() != null) {
            if (req.attachments().size() > 3) {
                throw new IllegalArgumentException("参考图片最多 3 张");
            }
            for (com.sonarcad.workflow.session.AttachmentRef a : req.attachments()) {
                if (a == null || !"session-attachments".equals(a.bucket())) {
                    throw new IllegalArgumentException("附件引用桶非法（限 session-attachments）");
                }
                if (a.objectKey() == null || !a.objectKey().matches("^[0-9a-f]{16}/.+")) {
                    throw new IllegalArgumentException("附件引用 object_key 非法（须为内容寻址形态）");
                }
            }
        }
        DesignSessionEntity created = req.memoryIds() == null || req.memoryIds().isEmpty()
                ? sessionService.create(req.projectId(), req.title(), req.requirement(), req.kbIds(), req.attachments(), userId)
                : memories.createSession(req.projectId(), req.title(), req.requirement(), req.kbIds(), req.attachments(),
                        userId, isAdmin(roles), req.memoryIds());
        auditRecorder.record(userId, "session.create", "session", created.getId(),
                Map.of("title", req.title(), "project_id", req.projectId()), clientIp(request));
        return ApiResponse.ok(created);
    }

    @GetMapping
    @PreAuthorize("hasAnyRole('admin','designer','reviewer','viewer')")
    public ApiResponse<Page<DesignSessionEntity>> list(
            @RequestParam(required = false) String projectId,
            @RequestParam(defaultValue = "1") long page,
            @RequestParam(defaultValue = "20") long size,
            @RequestHeader(value = "X-User-Id", required = false) String userId,
            @RequestHeader(value = "X-User-Roles", required = false) String roles) {
        // T13.4：admin 全量；其余仅见可见项目（owner/成员）的会话
        List<String> visible = isAdmin(roles) ? null : visibilityMapper.visibleProjectIds(userId);
        return ApiResponse.ok(sessionService.list(projectId, page, Math.min(size, 100), visible));
    }

    @GetMapping("/{id}")
    @PreAuthorize("hasAnyRole('admin','designer','reviewer','viewer')")
    public ApiResponse<DesignSessionEntity> get(@PathVariable String id,
                                                @RequestHeader(value = "X-User-Id", required = false) String userId,
                                                @RequestHeader(value = "X-User-Roles", required = false) String roles) {
        DesignSessionEntity s = sessionService.get(id);
        if (!isAdmin(roles)) {
            sessionService.assertVisible(s, userId);
        }
        return ApiResponse.ok(s);
    }

    @GetMapping("/{id}/allowed-events")
    @PreAuthorize("hasAnyRole('admin','designer','reviewer','viewer')")
    public ApiResponse<Map<String, Object>> allowedEvents(@PathVariable String id,
                                                          @RequestHeader(value = "X-User-Id", required = false) String userId,
                                                          @RequestHeader(value = "X-User-Roles", required = false) String roles) {
        DesignSessionEntity s = sessionService.get(id);
        if (!isAdmin(roles)) {
            sessionService.assertVisible(s, userId);
        }
        return ApiResponse.ok(sessionService.allowedEvents(id));
    }

    public record FireEventRequest(String event, String stage, Integer version,
                                   @com.fasterxml.jackson.annotation.JsonProperty("input_id") String inputId) {
        public FireEventRequest(String event, String stage, Integer version) { this(event,stage,version,null); }
    }
    public record ReconcileRequest(String stage, Integer version) {}

    /** 复用已落库的当前产物。和 failed 重试分开，不重算，不批准，不写回知识库。 */
    @PostMapping("/{id}/reconcile")
    @PreAuthorize("hasAnyRole('admin','designer')")
    public ApiResponse<DesignSessionEntity> reconcile(@PathVariable String id, @RequestBody ReconcileRequest req,
            @RequestHeader(value = "X-User-Id", required = false) String userId,
            @RequestHeader(value = "X-User-Roles", required = false) String roles) {
        if (!isAdmin(roles)) sessionService.assertVisible(sessionService.get(id), userId);
        DesignSessionEntity result = sessionService.finishStage(id, req.stage(), req.version(), true);
        auditRecorder.record(userId, "session.reconcile", "session", id,
                Map.of("stage", req.stage(), "version", req.version(), "next", result.getCurrentStage()), null);
        return ApiResponse.ok(result);
    }

    @PostMapping("/{id}/events")
    @PreAuthorize("hasAnyRole('admin','designer') and " +
            "((#p1.event() == 'FAIL' or #p1.event() == 'STAGE_DONE') == (authentication.name == 'py-engine-worker'))")
    public ApiResponse<DesignSessionEntity> fireEvent(@PathVariable String id, @RequestBody FireEventRequest req,
                                                      @RequestHeader(value = "X-User-Id", required = false) String userId,
                                                      @RequestHeader(value = "X-User-Roles", required = false) String roles) {
        DesignSessionEntity current = sessionService.get(id);
        if (!isAdmin(roles)) {
            sessionService.assertVisible(current, userId);
        }
        PipelineEvent event;
        try {
            event = PipelineEvent.valueOf(req.event());
        } catch (Exception e) {
            throw new IllegalArgumentException("未知事件: " + req.event());
        }
        if (event == PipelineEvent.COMPLETE) {
            throw new IllegalArgumentException("完成必须经对应阶段结果核对");
        }
        if (event == PipelineEvent.FAIL) {
            return ApiResponse.ok(sessionService.failStage(id, req.stage(), req.inputId()));
        }
        if (event == PipelineEvent.STAGE_DONE) {
            return ApiResponse.ok(sessionService.finishStage(id, req.stage(), req.version(), false));
        }
        return ApiResponse.ok(sessionService.fireEvent(id, event));
    }

    /** 删除会话（admin）：终态直接删；运行中/暂停须 force（会话删除级联说明见 SessionCleanupService）。 */
    @DeleteMapping("/{id}")
    @PreAuthorize("hasRole('admin')")
    public ApiResponse<Map<String, Object>> delete(@PathVariable String id,
                                                   @RequestParam(defaultValue = "false") boolean force,
                                                   @RequestHeader(value = "X-User-Id", required = false) String userId) {
        Map<String, Object> result = cleanupService.delete(id, force);
        auditRecorder.record(userId, "session.delete", "session", id,
                Map.of("force", force), null);
        return ApiResponse.ok(result);
    }

    /**
     * 批量删除（admin）：DELETE /sessions?ids=a,b,c&force=。薄循环逐条调 {@link SessionCleanupService#delete}
     * （每次独立事务），逐条容错——部分失败不拖垮整批，返回逐条结果与汇总计数。
     */
    @DeleteMapping
    @PreAuthorize("hasRole('admin')")
    public ApiResponse<Map<String, Object>> deleteBatch(@RequestParam String ids,
                                                        @RequestParam(defaultValue = "false") boolean force,
                                                        @RequestHeader(value = "X-User-Id", required = false) String userId) {
        java.util.List<Map<String, Object>> results = new java.util.ArrayList<>();
        int deleted = 0;
        for (String id : ids.split(",")) {
            String trimmed = id.trim();
            if (trimmed.isEmpty()) continue;
            Map<String, Object> row = new java.util.LinkedHashMap<>();
            row.put("id", trimmed);
            try {
                cleanupService.delete(trimmed, force);
                row.put("deleted", true);
                auditRecorder.record(userId, "session.delete", "session", trimmed,
                        Map.of("force", force, "batch", true), null);
                deleted++;
            } catch (IllegalArgumentException | org.springframework.web.server.ResponseStatusException e) {
                row.put("deleted", false);
                row.put("error", e instanceof org.springframework.web.server.ResponseStatusException
                        ? ((org.springframework.web.server.ResponseStatusException) e).getReason()
                        : e.getMessage());
            }
            results.add(row);
        }
        Map<String, Object> summary = new java.util.LinkedHashMap<>();
        summary.put("results", results);
        summary.put("deleted_count", deleted);
        summary.put("failed_count", results.size() - deleted);
        return ApiResponse.ok(summary);
    }

    /** 客户端 IP：优先网关转发的 X-Forwarded-For 首段（Spring Cloud Gateway 默认追加）。 */
    private String clientIp(jakarta.servlet.http.HttpServletRequest request) {
        String xff = request.getHeader("X-Forwarded-For");
        if (xff != null && !xff.isBlank()) {
            return xff.split(",")[0].trim();
        }
        return request.getRemoteAddr();
    }
}
