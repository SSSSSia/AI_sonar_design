package com.sonarcad.workflow.session;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.sonarcad.workflow.mq.TaskPublisher;
import com.sonarcad.workflow.notify.NotifyClient;
import com.sonarcad.workflow.notify.NotifyMessages;
import com.sonarcad.workflow.statemachine.PipelineEvent;
import com.sonarcad.workflow.statemachine.PipelineStatus;
import com.sonarcad.workflow.statemachine.PipelineTransitions;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.web.server.ResponseStatusException;

import java.time.OffsetDateTime;
import java.util.Map;

/**
 * 会话服务：状态转移按 PipelineTransitions 裁决后落库（乐观 where 条件防并发双写）。
 * T1.7 起 START 事件同时投递 MQ 任务给 py-engine（本期先落状态）。
 * T4.1 起关键转移同时向 notify 发布 WS 进度/审阅请求（失败仅告警，推送是增强不是权威）。
 */
@Service
public class SessionService {

    private final DesignSessionMapper mapper;
    private final IrSnapshotMapper irSnapshotMapper;
    private final TaskPublisher taskPublisher;
    private final NotifyClient notifyClient;
    private final UserLookupMapper userLookupMapper;
    private final ProjectLookupMapper projectLookupMapper;
    private final KbBaseLookupMapper kbBaseLookupMapper;
    private final CadTuneLookupMapper cadTuneLookupMapper;
    private final ProjectVisibilityMapper projectVisibilityMapper;

    public SessionService(DesignSessionMapper mapper, IrSnapshotMapper irSnapshotMapper,
                          TaskPublisher taskPublisher, NotifyClient notifyClient,
                          UserLookupMapper userLookupMapper, ProjectLookupMapper projectLookupMapper,
                          KbBaseLookupMapper kbBaseLookupMapper, CadTuneLookupMapper cadTuneLookupMapper,
                          ProjectVisibilityMapper projectVisibilityMapper) {
        this.mapper = mapper;
        this.irSnapshotMapper = irSnapshotMapper;
        this.taskPublisher = taskPublisher;
        this.notifyClient = notifyClient;
        this.userLookupMapper = userLookupMapper;
        this.projectLookupMapper = projectLookupMapper;
        this.kbBaseLookupMapper = kbBaseLookupMapper;
        this.cadTuneLookupMapper = cadTuneLookupMapper;
        this.projectVisibilityMapper = projectVisibilityMapper;
    }

    /**
     * 创建会话（pending）。requirement 非空时固化为 IR0 快照 v1（created_by=user），
     * 供 A1 消费（A-04：需求原文一经创建不可变，修订 = 新会话或 IR0 新快照）。
     * kbIds 非空时逐个校验存在（PHASE-006 D6-6）；null/空 = Agent 自主决策模式。
     * attachments 非空时写入 IR0（T18.5，ADR-017：参考图片 MinIO 引用，A1 经 VLM 预读；
     * 引用已在控制器校验白名单桶——这里只透传）。
     */
    @Transactional
    public DesignSessionEntity create(String projectId, String title, String requirement,
                                      java.util.List<String> kbIds,
                                      java.util.List<AttachmentRef> attachments, String createdBy) {
        return create(projectId, title, requirement, kbIds, attachments, createdBy, java.util.List.of());
    }

    DesignSessionEntity create(String projectId, String title, String requirement,
                               java.util.List<String> kbIds, java.util.List<AttachmentRef> attachments,
                               String createdBy, java.util.List<ProjectMemoryService.Memory> selected) {
        DesignSessionEntity s = new DesignSessionEntity();
        s.setProjectId(projectId);
        s.setTitle(title);
        s.setPipelineStatus(PipelineStatus.pending.name());
        s.setCreatedBy(createdBy);
        if (kbIds != null && !kbIds.isEmpty()) {
            s.setKbIds(serializeKbIds(validateKbIds(kbIds)));
        }
        mapper.insert(s);
        if (requirement != null && !requirement.isBlank()) {
            IrSnapshotEntity ir0 = new IrSnapshotEntity();
            ir0.setSessionId(s.getId());
            ir0.setIrType("IR0");
            ir0.setVersion(1);
            ir0.setSchemaVersion("v1");
            ir0.setContent(serializeIr0(requirement, attachments, selected));
            ir0.setCreatedBy("user");
            irSnapshotMapper.insert(ir0);
        }
        if (kbIds != null && !kbIds.isEmpty()) {
            // 创建响应直接带库名（前端抽屉/toast 即显，不等二次查询）
            s.setKbNames(validateKbIds(kbIds).stream()
                    .map(KbBaseLookupEntity::getName)
                    .collect(java.util.stream.Collectors.toList()));
        }
        return s;
    }

    /** PHASE-006 D6-6：无效 kb_id 创建时报 400（优于运行时静默零命中）。uuid 列格式预检防 DB 500。 */
    private java.util.List<KbBaseLookupEntity> validateKbIds(java.util.List<String> kbIds) {
        java.util.LinkedHashSet<String> distinct = new java.util.LinkedHashSet<>(kbIds);
        for (String id : distinct) {
            if (!id.matches("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "知识库不存在: " + id);
            }
        }
        java.util.List<KbBaseLookupEntity> found = kbBaseLookupMapper.selectList(
                new LambdaQueryWrapper<KbBaseLookupEntity>().in(KbBaseLookupEntity::getId, distinct));
        java.util.Set<String> foundIds = found.stream()
                .map(KbBaseLookupEntity::getId)
                .collect(java.util.stream.Collectors.toSet());
        for (String id : distinct) {
            if (!foundIds.contains(id)) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "知识库不存在: " + id);
            }
        }
        // 保持去重后的请求顺序
        java.util.List<KbBaseLookupEntity> ordered = new java.util.ArrayList<>();
        for (String id : distinct) {
            found.stream().filter(r -> r.getId().equals(id)).findFirst().ifPresent(ordered::add);
        }
        return ordered;
    }

    private String serializeKbIds(java.util.List<KbBaseLookupEntity> bases) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < bases.size(); i++) {
            if (i > 0) sb.append(",");
            sb.append('"').append(bases.get(i).getId()).append('"');
        }
        return sb.append("]").toString();
    }

    private String serializeIr0(String requirement, java.util.List<AttachmentRef> attachments,
                                java.util.List<ProjectMemoryService.Memory> selected) {
        try {
            // T18.5 加法演进（ADR-017）：attachments 非空才放键——旧形态（纯 raw_text）逐字节保留；
            // Map.of 不收 null 值，故用 LinkedHashMap 分 key 构造
            java.util.Map<String, Object> ir0 = new java.util.LinkedHashMap<>();
            ir0.put("raw_text", requirement);
            if (!selected.isEmpty()) {
                ir0.put("memory_refs", selected.stream().map(ProjectMemoryService.Memory::reference).toList());
            }
            if (attachments != null && !attachments.isEmpty()) {
                ir0.put("attachments", attachments);
            }
            return new com.fasterxml.jackson.databind.ObjectMapper().writeValueAsString(ir0);
        } catch (Exception e) {
            throw new IllegalStateException("IR0 序列化失败", e);
        }
    }

    public DesignSessionEntity get(String id) {
        DesignSessionEntity s = mapper.selectById(id);
        if (s == null) throw new ResponseStatusException(HttpStatus.NOT_FOUND, "会话不存在: " + id);
        fillCreatorNames(java.util.List.of(s));
        fillProjectNames(java.util.List.of(s));
        fillKbNames(java.util.List.of(s));
        fillTuneStatus(java.util.List.of(s));
        return s;
    }

    /** 无可见性约束（内部调用兼容入口）。 */
    public Page<DesignSessionEntity> list(String projectId, long page, long size) {
        return list(projectId, page, size, null);
    }

    /**
     * 列表（T13.4 可见性 overload）：visibleProjectIds 为 null = 不限制（admin）；
     * 非 null 空表 = 无可见项目（直接空页）。控制器负责按角色解析后传入。
     */
    public Page<DesignSessionEntity> list(String projectId, long page, long size,
                                          java.util.List<String> visibleProjectIds) {
        if (visibleProjectIds != null && visibleProjectIds.isEmpty()) {
            return new Page<>(page, size);
        }
        Page<DesignSessionEntity> p = mapper.selectPage(new Page<>(page, size),
                new LambdaQueryWrapper<DesignSessionEntity>()
                        .eq(projectId != null, DesignSessionEntity::getProjectId, projectId)
                        .in(visibleProjectIds != null, DesignSessionEntity::getProjectId, visibleProjectIds)
                        .orderByDesc(DesignSessionEntity::getCreatedAt));
        fillCreatorNames(p.getRecords());
        fillProjectNames(p.getRecords());
        fillKbNames(p.getRecords());
        fillTuneStatus(p.getRecords());
        return p;
    }

    /**
     * 会话所属项目可见性断言（T13.4）：admin 直通；owner/成员通过；
     * 404（不暴露存在性，与 biz ProjectController.get 同口径）。
     */
    public void assertVisible(DesignSessionEntity s, String userId) {
        if (userId == null || userId.isBlank()) {
            throw new ResponseStatusException(HttpStatus.NOT_FOUND, "会话不存在: " + s.getId());
        }
        if (!projectVisibilityMapper.canSeeProject(s.getProjectId(), userId)) {
            throw new ResponseStatusException(HttpStatus.NOT_FOUND, "会话不存在: " + s.getId());
        }
    }

    /** kb_ids JSON 数组 → 库名列表（kb_bases 同库只读回填，与 fillProjectNames 同模式；PHASE-006）。 */
    private void fillKbNames(java.util.List<DesignSessionEntity> sessions) {
        java.util.Set<String> ids = new java.util.HashSet<>();
        for (DesignSessionEntity s : sessions) {
            ids.addAll(parseKbIds(s.getKbIds()));
        }
        if (ids.isEmpty()) return;
        java.util.List<KbBaseLookupEntity> rows = kbBaseLookupMapper.selectList(
                new LambdaQueryWrapper<KbBaseLookupEntity>()
                        .in(KbBaseLookupEntity::getId, ids)
                        .select(KbBaseLookupEntity::getId, KbBaseLookupEntity::getName));
        java.util.Map<String, String> byId = new java.util.HashMap<>();
        for (KbBaseLookupEntity r : rows) {
            byId.put(r.getId(), r.getName());
        }
        for (DesignSessionEntity s : sessions) {
            java.util.List<String> parsed = parseKbIds(s.getKbIds());
            if (parsed.isEmpty()) continue;
            java.util.List<String> names = new java.util.ArrayList<>();
            for (String id : parsed) {
                String name = byId.get(id);
                if (name != null) names.add(name);
            }
            if (!names.isEmpty()) s.setKbNames(names);
        }
    }

    /** 活跃微调会话回填（PHASE-008 T8.6）：cad_tune_sessions 同库只读，会话详情/列表带 tune 状态。
     *  仅回填 active（审阅警示只关心进行中）；design_session_id 列读回带横线，与归一化 id 对齐后匹配。 */
    private void fillTuneStatus(java.util.List<DesignSessionEntity> sessions) {
        java.util.Set<String> ids = sessions.stream()
                .map(DesignSessionEntity::getId)
                .filter(id -> id != null && !id.isBlank())
                .collect(java.util.stream.Collectors.toSet());
        if (ids.isEmpty()) return;
        java.util.List<CadTuneLookupEntity> rows = cadTuneLookupMapper.selectList(
                new LambdaQueryWrapper<CadTuneLookupEntity>()
                        .in(CadTuneLookupEntity::getDesignSessionId, ids)
                        .eq(CadTuneLookupEntity::getStatus, "active"));
        if (rows.isEmpty()) return;
        java.util.Map<String, CadTuneLookupEntity> bySid = new java.util.HashMap<>();
        for (CadTuneLookupEntity r : rows) {
            bySid.put(r.getDesignSessionId().replace("-", ""), r);
        }
        for (DesignSessionEntity s : sessions) {
            CadTuneLookupEntity t = bySid.get(s.getId());
            if (t != null) {
                s.setTuneId(t.getId());
                s.setTuneStatus(t.getStatus());
            }
        }
    }

    /** kb_ids JSON 数组字符串容错解析（null/坏 JSON/非数组 → 空列表，D-05 如实不炸）。 */
    public static java.util.List<String> parseKbIds(String kbIds) {
        if (kbIds == null || kbIds.isBlank()) return java.util.List.of();
        try {
            com.fasterxml.jackson.databind.JsonNode node =
                    new com.fasterxml.jackson.databind.ObjectMapper().readTree(kbIds);
            java.util.List<String> out = new java.util.ArrayList<>();
            if (node.isArray()) {
                for (com.fasterxml.jackson.databind.JsonNode n : node) {
                    if (n.isTextual() && !n.asText().isBlank()) out.add(n.asText());
                }
            }
            return out;
        } catch (Exception e) {
            return java.util.List.of();
        }
    }

    /** project_id → 项目名（projects 由 biz 维护、同库只读；删除悬空时留空，前端回退短 id）。 */
    private void fillProjectNames(java.util.List<DesignSessionEntity> sessions) {
        java.util.Set<String> ids = sessions.stream()
                .map(DesignSessionEntity::getProjectId)
                .filter(id -> id != null && !id.isBlank())
                .collect(java.util.stream.Collectors.toSet());
        if (ids.isEmpty()) return;
        java.util.List<ProjectLookupEntity> rows = projectLookupMapper.selectList(
                new LambdaQueryWrapper<ProjectLookupEntity>()
                        .in(ProjectLookupEntity::getId, ids)
                        .select(ProjectLookupEntity::getId, ProjectLookupEntity::getName));
        java.util.Map<String, String> byId = new java.util.HashMap<>();
        for (ProjectLookupEntity r : rows) {
            byId.put(r.getId(), r.getName());
        }
        for (DesignSessionEntity s : sessions) {
            if (s.getProjectId() == null) continue;
            String name = byId.get(s.getProjectId());
            if (name != null) s.setProjectName(name);
        }
    }

    /** created_by UUID → username（审查 P1-2：界面不再裸吐 UUID）。users 与本服务同库，直接查。 */
    private void fillCreatorNames(java.util.List<DesignSessionEntity> sessions) {
        java.util.Set<String> ids = sessions.stream()
                .map(DesignSessionEntity::getCreatedBy)
                .filter(id -> id != null && id.matches("[0-9a-fA-F-]{32,36}"))
                .collect(java.util.stream.Collectors.toSet());
        if (ids.isEmpty()) return;
        java.util.List<UserLookupEntity> rows = userLookupMapper.selectList(
                new LambdaQueryWrapper<UserLookupEntity>()
                        .in(UserLookupEntity::getId, ids)
                        .select(UserLookupEntity::getId, UserLookupEntity::getUsername));
        java.util.Map<String, String> byId = new java.util.HashMap<>();
        for (UserLookupEntity r : rows) {
            byId.put(r.getId().replace("-", "").toLowerCase(), r.getUsername());
        }
        for (DesignSessionEntity s : sessions) {
            if (s.getCreatedBy() == null) continue;
            String name = byId.get(s.getCreatedBy().replace("-", "").toLowerCase());
            if (name != null) s.setCreatedByName(name);
        }
    }

    @Transactional
    public DesignSessionEntity failStage(String id, String stage, String inputId) {
        if (stage == null || !stage.matches("A[1-5]") || inputId == null || inputId.isBlank())
            throw stale("失败事件缺少阶段与输入版本");
        mapper.lockForDecision(id);
        DesignSessionEntity session = get(id);
        int n = stage.charAt(1) - '0';
        var heads = irSnapshotMapper.latestHeads(id);
        if (!stage.equals(session.getCurrentStage()) || !"running".equals(session.getPipelineStatus())
                || heads.stream().noneMatch(row -> ("IR"+(n-1)).equals(row.getIrType())
                    && row.getInvalidatedAt()==null && inputId.replace("-", "").equalsIgnoreCase(row.getId().replace("-", "")))
                || heads.stream().anyMatch(row -> ("IR"+n).equals(row.getIrType()) && row.getInvalidatedAt()==null)) {
            throw stale("该任务已被替换或已产出结果");
        }
        return fireEvent(id, PipelineEvent.FAIL);
    }

    @Transactional
    public DesignSessionEntity fireEvent(String id, PipelineEvent event) {
        DesignSessionEntity s = get(id);

        // 阶段完成必须绑定 Worker 写入的具体版本，不能根据收到消息时的会话阶段猜测。
        if (event == PipelineEvent.STAGE_DONE) {
            throw stale("请随完成事件提供产出阶段和版本");
        }
        if ((event == PipelineEvent.RESUME || event == PipelineEvent.PAUSE) && managedPause(s)) {
            throw stale("建模、复验与审阅由流程管理，请使用当前阶段的操作");
        }

        // RETRY（阶段 5 验收反馈）：失败会话按 current_stage 重派；转移前先校验阶段可派发，
        // 避免"先转 running 再发现派不了"的脏状态。
        if (event == PipelineEvent.RETRY || event == PipelineEvent.RESUME) {
            String stage = s.getCurrentStage() == null ? "" : s.getCurrentStage();
            if (!stage.matches("A[1-5]")) {
                throw new ResponseStatusException(HttpStatus.CONFLICT,
                        "失败会话无可重试阶段（current_stage=" + stage + "）");
            }
        }

        PipelineStatus current = PipelineStatus.valueOf(s.getPipelineStatus());
        PipelineStatus target = PipelineTransitions.targetOf(current, event);
        if (target == null) {
            throw new ResponseStatusException(HttpStatus.CONFLICT,
                    "非法状态转移: " + current + " --" + event + "--> （允许: " + PipelineTransitions.allowedEvents(current) + "）");
        }
        DesignSessionEntity patch = new DesignSessionEntity();
        patch.setPipelineStatus(target.name());
        // START 即标记 A1（启动空窗修复）：不等 worker 接单回写，前端时间线/阶段列从第一屏就有值
        if (event == PipelineEvent.START) patch.setCurrentStage("A1");
        int updated = mapper.update(patch, new LambdaQueryWrapper<DesignSessionEntity>()
                .eq(DesignSessionEntity::getId, id)
                .eq(DesignSessionEntity::getPipelineStatus, current.name())
                .eq(s.getCurrentStage() != null, DesignSessionEntity::getCurrentStage, s.getCurrentStage())
                .isNull(s.getCurrentStage() == null, DesignSessionEntity::getCurrentStage));
        if (updated == 0) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "状态已被并发修改，请重试");
        }
        // START 成功后投递首个管线任务（A1 需求解析；echo 保留为 /debug 联通性任务）
        if (event == PipelineEvent.START) {
            s.setCurrentStage("A1");
            taskPublisher.publishA1Task(id);
            afterCommit(() -> notifyClient.publish(id, NotifyMessages.taskProgress("A1", "running",
                    NotifyMessages.stageProgress("A1"), "需求解析已排队")));
        } else if (event == PipelineEvent.COMPLETE || event == PipelineEvent.FAIL) {
            String stage = s.getCurrentStage() == null ? "A5" : s.getCurrentStage();
            afterCommit(() -> notifyClient.publish(id, NotifyMessages.taskProgress(NotifyMessages.contractStage(stage),
                    event == PipelineEvent.COMPLETE ? "completed" : "failed",
                    event == PipelineEvent.COMPLETE ? 100 : NotifyMessages.stageProgress(stage), null)));
        } else if (event == PipelineEvent.PAUSE) {
            String stage = s.getCurrentStage() == null ? "A1" : s.getCurrentStage();
            afterCommit(() -> notifyClient.publish(id, NotifyMessages.taskProgress(NotifyMessages.contractStage(stage),
                    "paused", NotifyMessages.stageProgress(stage), "已手动暂停")));
        } else if (event == PipelineEvent.RETRY || event == PipelineEvent.RESUME) {
            String stage = s.getCurrentStage();
            int n = stage.charAt(1) - '0';
            String reviewId = n <= 3 ? mapper.pendingRework(id, stage, "IR" + (n - 1), "IR" + n) : null;
            if (reviewId != null) {
                taskPublisher.publishRework(id, stage, reviewId);
            } else switch (stage) {
                case "A1" -> taskPublisher.publishA1Task(id);
                case "A2" -> taskPublisher.publishA2Task(id);
                case "A3" -> taskPublisher.publishA3Task(id);
                case "A4" -> taskPublisher.publishA4Task(id);
                case "A5" -> taskPublisher.publishA5Task(id);
                default -> throw new IllegalStateException("未知重试阶段: " + stage);
            }
            afterCommit(() -> notifyClient.publish(id, NotifyMessages.taskProgress(NotifyMessages.contractStage(stage), "running",
                    NotifyMessages.stageProgress(stage), "任务已重新排队 " + stage)));
        }
        s.setPipelineStatus(target.name());
        return s;
    }

    private static boolean managedPause(DesignSessionEntity s) {
        String stage = s.getCurrentStage();
        return "gate1".equals(stage) || "gate2".equals(stage) || "A3".equals(stage) || "A4".equals(stage);
    }

    public Map<String, Object> allowedEvents(String id) {
        var s = get(id);
        var events = new java.util.HashSet<>(PipelineTransitions.allowedEvents(
                PipelineStatus.valueOf(s.getPipelineStatus())));
        events.remove(PipelineEvent.COMPLETE);
        events.remove(PipelineEvent.FAIL);
        if (managedPause(s)) {
            events.remove(PipelineEvent.RESUME);
            events.remove(PipelineEvent.PAUSE);
        }
        return Map.of("events", events);
    }

    /**
     * 正常 Worker 回调与人工对账共用。先锁会话，后读最新快照，锁序与审阅/修订一致。
     * 仅确认当前已完成阶段，A2/A4 不派发后续任务，必须停在相应审阅关。
     * 状态变更、待投递记录共用一次数据库提交。
     */
    @Transactional
    public DesignSessionEntity finishStage(String id, String stage, Integer version, boolean recovery) {
        if (stage == null || !stage.matches("A[1-5]") || version == null || version < 1) {
            throw stale("请提供产出阶段 A1–A5 和有效快照版本");
        }
        mapper.lockForDecision(id);
        DesignSessionEntity s = get(id);
        String status = s.getPipelineStatus();
        String next = switch (stage) {
            case "A1" -> "A2";
            case "A2" -> "gate1";
            case "A3" -> "A4";
            case "A4" -> "gate2";
            default -> "A5";
        };
        boolean gate = next.startsWith("gate");
        boolean sameStage = stage.equals(s.getCurrentStage());
        boolean repeat = !recovery && !sameStage && next.equals(s.getCurrentStage());
        boolean paused = "paused".equals(status);
        boolean done = "A5".equals(stage) && sameStage && "completed".equals(status);
        if ((!sameStage && !repeat) || (!"running".equals(status) && !paused && !done)) {
            throw stale("会话已切换阶段或停止，请刷新");
        }

        Map<String, IrSnapshotEntity> heads = new java.util.HashMap<>();
        for (var row : irSnapshotMapper.latestHeads(id)) {
            if (row.getInvalidatedAt() == null) heads.put(row.getIrType(), row);
        }
        int n = stage.charAt(1) - '0';
        IrSnapshotEntity output = heads.get("IR" + n);
        if (output == null || !stage.equals(output.getCreatedBy()) || !version.equals(output.getVersion())) {
            throw stale("未找到该阶段最新有效产物，请刷新并核对版本");
        }
        // 人工对账先于正常回调时，后到的同版本回调仅确认，不重复发消息。
        if (repeat) return s;
        for (int i = n + 1; i <= 5; i++) {
            if (heads.containsKey("IR" + i)) throw stale("已有下游产物，不能重复推进");
        }
        checkInput(heads.get("IR" + (n - 1)), output);
        if (n == 4) checkInput(heads.get("IR2"), output);
        if (n == 5) {
            for (int i=1; i<=3; i++) checkInput(heads.get("IR" + i),output);
            if (!irSnapshotMapper.approvedDelivery(id,heads.get("IR2").getId(),heads.get("IR3").getId(),heads.get("IR4").getId()))
                throw stale("知识候选与批准版本不一致");
            if (done) return s;
            if (paused) throw stale("会话已暂停，请先恢复");
            return fireEvent(id, PipelineEvent.COMPLETE);
        }
        if (paused) {
            // 微调正向联动在 paused 下由已修订 IR2 派发 A3，再复验、重挂 gate2。
            // 其他暂停只允许回到审阅关，不允许人工暂停后继续执行新任务。
            if (!gate && !(n == 3 && "e1_forward".equals(heads.get("IR2").getCreatedBy()))) {
                throw stale("手动暂停的会话不能续派，请先恢复运行");
            }
        } else if (n >= 3 && !irSnapshotMapper.authorizedModelInput(id, heads.get("IR2").getId())) {
            throw stale("当前方案缺少匹配的审阅记录，不能恢复建模或校验");
        }

        // 在首次续派时即占用下一阶段，不再等下游 Worker 启动后才切换。
        DesignSessionEntity patch = new DesignSessionEntity();
        patch.setCurrentStage(next);
        patch.setPipelineStatus(gate ? "paused" : status);
        if (mapper.update(patch, new LambdaQueryWrapper<DesignSessionEntity>()
                .eq(DesignSessionEntity::getId, id)
                .eq(DesignSessionEntity::getCurrentStage, stage)
                .eq(DesignSessionEntity::getPipelineStatus, status)) != 1) {
            throw stale("阶段已被其他操作推进，请刷新");
        }
        s.setCurrentStage(next);
        s.setPipelineStatus(patch.getPipelineStatus());
        if (n == 1) taskPublisher.publishA2Task(id);
        if (n == 3) taskPublisher.publishA4Task(id);
        // 仅在待发任务与阶段更新一起提交后通知。
        String reviewed = n == 2 ? "IR2" : "IR3";
        afterCommit(() -> {
            notifyClient.publish(id, NotifyMessages.taskProgress(NotifyMessages.contractStage(next),
                    gate ? "paused" : "running", NotifyMessages.stageProgress(next),
                    gate ? "等待人工裁决" : (n == 1 ? "A2 方案生成中" : "A4 合规校验中")));
            if (gate) notifyClient.publish(id, NotifyMessages.reviewRequest(next, reviewed,
                    String.valueOf(heads.get(reviewed).getVersion()), s.getTitle()));
        });
        return s;
    }

    private static void checkInput(IrSnapshotEntity input, IrSnapshotEntity output) {
        if (input == null || input.getCreatedAt() == null || output.getCreatedAt() == null
                || output.getCreatedAt().isBefore(input.getCreatedAt())) {
            throw stale("上游输入已变化或失效，请重新核对任务版本");
        }
    }

    private static ResponseStatusException stale(String reason) {
        return new ResponseStatusException(HttpStatus.CONFLICT, reason);
    }

    private static void afterCommit(Runnable action) {
        if (!TransactionSynchronizationManager.isSynchronizationActive()) {
            action.run();
            return;
        }
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override public void afterCommit() { action.run(); }
        });
    }

    /** 审阅关恢复（T2.2）：paused → running + current_stage=下一棒，乐观更新（并发双裁决在此收敛 409）。 */
    public void resumeFromGate(String id, String gate, String nextStage) {
        DesignSessionEntity patch = new DesignSessionEntity();
        patch.setPipelineStatus(PipelineStatus.running.name());
        patch.setCurrentStage(nextStage);
        int updated = mapper.update(patch, new LambdaQueryWrapper<DesignSessionEntity>()
                .eq(DesignSessionEntity::getId, id)
                .eq(DesignSessionEntity::getCurrentStage, gate)
                .eq(DesignSessionEntity::getPipelineStatus, PipelineStatus.paused.name()));
        if (updated == 0) {
            throw new ResponseStatusException(HttpStatus.CONFLICT,
                    "审阅关恢复失败：会话不在 paused 状态（可能已被并发裁决）");
        }
        afterCommit(() -> notifyClient.publish(id, NotifyMessages.taskProgress(nextStage, "running",
                NotifyMessages.stageProgress(nextStage), null)));
    }

}
