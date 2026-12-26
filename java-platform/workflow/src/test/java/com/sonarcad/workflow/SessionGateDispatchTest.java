package com.sonarcad.workflow;

import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.sonarcad.workflow.mq.TaskPublisher;
import com.sonarcad.workflow.notify.NotifyClient;
import com.sonarcad.workflow.session.DesignSessionEntity;
import com.sonarcad.workflow.session.DesignSessionMapper;
import com.sonarcad.workflow.session.IrSnapshotMapper;
import com.sonarcad.workflow.session.IrSnapshotEntity;
import com.sonarcad.workflow.web.SessionController;
import com.sonarcad.workflow.audit.AuditRecorder;
import java.time.OffsetDateTime;
import java.util.List;
import com.sonarcad.workflow.session.ProjectLookupMapper;
import com.sonarcad.workflow.session.SessionService;
import com.sonarcad.workflow.session.UserLookupMapper;
import com.sonarcad.workflow.statemachine.PipelineEvent;
import com.sonarcad.workflow.statemachine.PipelineStatus;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.web.server.ResponseStatusException;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/**
 * T2.2 审阅关接线单测：STAGE_DONE 分支按 current_stage 续派或暂停（mock 持久层，不起 Spring 容器）。
 */
class SessionGateDispatchTest {

    private DesignSessionMapper sessionMapper;
    private IrSnapshotMapper irSnapshotMapper;
    private TaskPublisher taskPublisher;
    private ProjectLookupMapper projectLookupMapper;
    private com.sonarcad.workflow.session.KbBaseLookupMapper kbBaseLookupMapper;
    private SessionService service;

    @BeforeEach
    void setUp() {
        sessionMapper = mock(DesignSessionMapper.class);
        irSnapshotMapper = mock(IrSnapshotMapper.class);
        taskPublisher = mock(TaskPublisher.class);
        projectLookupMapper = mock(ProjectLookupMapper.class);
        kbBaseLookupMapper = mock(com.sonarcad.workflow.session.KbBaseLookupMapper.class);
        service = new SessionService(sessionMapper, irSnapshotMapper, taskPublisher,
                mock(NotifyClient.class), mock(UserLookupMapper.class),
                projectLookupMapper, kbBaseLookupMapper,
                mock(com.sonarcad.workflow.session.CadTuneLookupMapper.class),
                mock(com.sonarcad.workflow.session.ProjectVisibilityMapper.class));
    }

    @Test
    void listFillsProjectNames() {
        // 纯 Mockito 不跑 MyBatis 启动，lambda 列缓存需手动注册（fillProjectNames 用 LambdaQueryWrapper）
        com.baomidou.mybatisplus.core.metadata.TableInfoHelper.initTableInfo(
                new org.apache.ibatis.builder.MapperBuilderAssistant(
                        new com.baomidou.mybatisplus.core.MybatisConfiguration(), ""),
                com.sonarcad.workflow.session.ProjectLookupEntity.class);
        DesignSessionEntity s = session("s1", "pending", null);
        s.setProjectId("p-1");
        Page<DesignSessionEntity> page = new Page<>(1, 10);
        page.setRecords(java.util.List.of(s));
        when(sessionMapper.selectPage(any(), any())).thenReturn(page);
        com.sonarcad.workflow.session.ProjectLookupEntity pe =
                new com.sonarcad.workflow.session.ProjectLookupEntity();
        pe.setId("p-1");
        pe.setName("人工测试");
        when(projectLookupMapper.selectList(any())).thenReturn(java.util.List.of(pe));

        Page<DesignSessionEntity> out = service.list(null, 1, 10);
        assertEquals("人工测试", out.getRecords().get(0).getProjectName());
    }

    @Test
    void listFillsKbNames() {
        com.baomidou.mybatisplus.core.metadata.TableInfoHelper.initTableInfo(
                new org.apache.ibatis.builder.MapperBuilderAssistant(
                        new com.baomidou.mybatisplus.core.MybatisConfiguration(), ""),
                com.sonarcad.workflow.session.KbBaseLookupEntity.class);
        DesignSessionEntity s = session("s1", "pending", null);
        s.setKbIds("[\"kb-1\",\"kb-2\"]");
        Page<DesignSessionEntity> page = new Page<>(1, 10);
        page.setRecords(java.util.List.of(s));
        when(sessionMapper.selectPage(any(), any())).thenReturn(page);
        when(projectLookupMapper.selectList(any())).thenReturn(java.util.List.of());
        com.sonarcad.workflow.session.KbBaseLookupEntity kb1 =
                new com.sonarcad.workflow.session.KbBaseLookupEntity();
        kb1.setId("kb-1");
        kb1.setName("默认知识库");
        when(kbBaseLookupMapper.selectList(any())).thenReturn(java.util.List.of(kb1));

        Page<DesignSessionEntity> out = service.list(null, 1, 10);
        // kb-2 已被删除（悬空引用）：只回填存在的库名，不炸、不补假名（A-16）
        assertEquals(java.util.List.of("默认知识库"), out.getRecords().get(0).getKbNames());
    }

    @Test
    void createPersistsKbIds() {
        com.baomidou.mybatisplus.core.metadata.TableInfoHelper.initTableInfo(
                new org.apache.ibatis.builder.MapperBuilderAssistant(
                        new com.baomidou.mybatisplus.core.MybatisConfiguration(), ""),
                com.sonarcad.workflow.session.KbBaseLookupEntity.class);
        com.sonarcad.workflow.session.KbBaseLookupEntity kb =
                new com.sonarcad.workflow.session.KbBaseLookupEntity();
        // uuid 列（V9）→ 非法格式在预检即 400；用合法 uuid 才走到 mapper stub
        kb.setId("0eb22589-055c-4453-921a-42206e2e6948");
        kb.setName("默认知识库");
        when(kbBaseLookupMapper.selectList(any())).thenReturn(java.util.List.of(kb));

        service.create("p-1", "标题", "需求",
                java.util.List.of("0eb22589-055c-4453-921a-42206e2e6948"), null, "u1");

        ArgumentCaptor<DesignSessionEntity> inserted = ArgumentCaptor.forClass(DesignSessionEntity.class);
        verify(sessionMapper).insert(inserted.capture());
        assertEquals(java.util.List.of("0eb22589-055c-4453-921a-42206e2e6948"),
                SessionService.parseKbIds(inserted.getValue().getKbIds()));
    }

    @Test
    void createRejectsMalformedKbId() {
        // 非法 uuid 格式：预检直接 400（不触 DB——真实场景曾打出 500）
        ResponseStatusException ex = assertThrows(ResponseStatusException.class,
                () -> service.create("p-1", "标题", "需求", java.util.List.of("kb-1"), null, "u1"));
        assertEquals(400, ex.getStatusCode().value());
    }

    @Test
    void createRejectsUnknownKbId() {
        when(kbBaseLookupMapper.selectList(any())).thenReturn(java.util.List.of());

        ResponseStatusException ex = assertThrows(ResponseStatusException.class,
                () -> service.create("p-1", "标题", "需求",
                        java.util.List.of("00000000-0000-0000-0000-000000000000"), null, "u1"));
        assertEquals(400, ex.getStatusCode().value());
    }

    @Test
    void createPersistsAttachmentsIntoIr0() {
        // T18.5（ADR-017）：attachments 随创建写进 IR0 快照 content（A1 经 VLM 预读引用）
        service.create("p-1", "标题", "参考该图设计拖曳体",
                null,
                java.util.List.of(new com.sonarcad.workflow.session.AttachmentRef(
                        "session-attachments", "0123456789abcdef/ref-photo.png",
                        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789")),
                "u1");

        ArgumentCaptor<com.sonarcad.workflow.session.IrSnapshotEntity> ir =
                ArgumentCaptor.forClass(com.sonarcad.workflow.session.IrSnapshotEntity.class);
        verify(irSnapshotMapper).insert(ir.capture());
        String content = ir.getValue().getContent();
        assertTrue(content.contains("\"raw_text\""));
        assertTrue(content.contains("\"attachments\""));
        assertTrue(content.contains("0123456789abcdef/ref-photo.png"));
        assertTrue(content.contains("session-attachments"));
    }

    @Test
    void createWithoutAttachmentsKeepsLegacyIr0() {
        // 旧形态逐字节：无 attachments 请求的 IR0 content 不含该键（回滚保证）
        service.create("p-1", "标题", "需求", null, null, "u1");

        ArgumentCaptor<com.sonarcad.workflow.session.IrSnapshotEntity> ir =
                ArgumentCaptor.forClass(com.sonarcad.workflow.session.IrSnapshotEntity.class);
        verify(irSnapshotMapper).insert(ir.capture());
        String content = ir.getValue().getContent();
        assertTrue(content.contains("\"raw_text\":\"需求\"") || content.contains("\"raw_text\": \"需求\"")
                        || content.contains("需求"),
                "raw_text 必在");
        assertFalse(content.contains("attachments"));
    }

    @Test
    void listFillsActiveTuneStatus() {
        // PHASE-008 T8.6：活跃微调会话回填（审阅警示与会话列表口径）
        com.baomidou.mybatisplus.core.metadata.TableInfoHelper.initTableInfo(
                new org.apache.ibatis.builder.MapperBuilderAssistant(
                        new com.baomidou.mybatisplus.core.MybatisConfiguration(), ""),
                com.sonarcad.workflow.session.CadTuneLookupEntity.class);
        com.sonarcad.workflow.session.CadTuneLookupMapper cadTuneLookupMapper =
                mock(com.sonarcad.workflow.session.CadTuneLookupMapper.class);
        service = new SessionService(sessionMapper, irSnapshotMapper, taskPublisher,
                mock(NotifyClient.class), mock(UserLookupMapper.class),
                projectLookupMapper, kbBaseLookupMapper, cadTuneLookupMapper,
                mock(com.sonarcad.workflow.session.ProjectVisibilityMapper.class));
        DesignSessionEntity s = session("s1nodash", "paused", "gate2");
        Page<DesignSessionEntity> page = new Page<>(1, 10);
        page.setRecords(java.util.List.of(s));
        when(sessionMapper.selectPage(any(), any())).thenReturn(page);
        when(projectLookupMapper.selectList(any())).thenReturn(java.util.List.of());
        com.sonarcad.workflow.session.CadTuneLookupEntity t =
                new com.sonarcad.workflow.session.CadTuneLookupEntity();
        t.setId("tune-1");
        // 列读回带横线（uuid 原生形态）——回填需与归一化无横线 id 对齐
        t.setDesignSessionId("s1-no-dash");
        t.setStatus("active");
        when(cadTuneLookupMapper.selectList(any())).thenReturn(java.util.List.of(t));

        Page<DesignSessionEntity> out = service.list(null, 1, 10);
        assertEquals("tune-1", out.getRecords().get(0).getTuneId());
        assertEquals("active", out.getRecords().get(0).getTuneStatus());
    }

    @Test
    void listWithoutActiveTuneLeavesFieldsNull() {
        com.baomidou.mybatisplus.core.metadata.TableInfoHelper.initTableInfo(
                new org.apache.ibatis.builder.MapperBuilderAssistant(
                        new com.baomidou.mybatisplus.core.MybatisConfiguration(), ""),
                com.sonarcad.workflow.session.CadTuneLookupEntity.class);
        com.sonarcad.workflow.session.CadTuneLookupMapper cadTuneLookupMapper =
                mock(com.sonarcad.workflow.session.CadTuneLookupMapper.class);
        service = new SessionService(sessionMapper, irSnapshotMapper, taskPublisher,
                mock(NotifyClient.class), mock(UserLookupMapper.class),
                projectLookupMapper, kbBaseLookupMapper, cadTuneLookupMapper,
                mock(com.sonarcad.workflow.session.ProjectVisibilityMapper.class));
        DesignSessionEntity s = session("s1", "paused", "gate2");
        Page<DesignSessionEntity> page = new Page<>(1, 10);
        page.setRecords(java.util.List.of(s));
        when(sessionMapper.selectPage(any(), any())).thenReturn(page);
        when(projectLookupMapper.selectList(any())).thenReturn(java.util.List.of());
        when(cadTuneLookupMapper.selectList(any())).thenReturn(java.util.List.of());

        Page<DesignSessionEntity> out = service.list(null, 1, 10);
        assertNull(out.getRecords().get(0).getTuneId());
        assertNull(out.getRecords().get(0).getTuneStatus());
    }

    private DesignSessionEntity session(String id, String status, String stage) {
        DesignSessionEntity s = new DesignSessionEntity();
        s.setId(id);
        s.setPipelineStatus(status);
        s.setCurrentStage(stage);
        return s;
    }

    private static IrSnapshotEntity head(int n) {
        IrSnapshotEntity row = new IrSnapshotEntity();
        row.setId("snapshot" + n);
        row.setIrType("IR" + n);
        row.setVersion(n + 1);
        org.springframework.test.util.ReflectionTestUtils.setField(row, "createdAt",
                OffsetDateTime.parse("2026-12-01T10:00:00Z").plusMinutes(n));
        row.setCreatedBy("A" + n);
        return row;
    }

    private void ready(String status, String stage, IrSnapshotEntity... rows) {
        when(sessionMapper.selectById("s1")).thenReturn(session("s1", status, stage));
        when(sessionMapper.update(any(), any())).thenReturn(1);
        when(irSnapshotMapper.latestHeads("s1")).thenReturn(List.of(rows));
    }

    @Test
    void stageDoneAfterA2PausesGate1() {
        ready("running", "A2", head(1), head(2));
        var out = service.finishStage("s1", "A2", 3, false);
        assertEquals(PipelineStatus.paused.name(), out.getPipelineStatus());
        assertEquals("gate1", out.getCurrentStage());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void stageDoneAfterA4PausesGate2() {
        ready("running", "A4", head(2), head(3), head(4));
        when(irSnapshotMapper.authorizedModelInput("s1", "snapshot2")).thenReturn(true);
        var out = service.finishStage("s1", "A4", 5, false);
        assertEquals(PipelineStatus.paused.name(), out.getPipelineStatus());
        assertEquals("gate2", out.getCurrentStage());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void stageDoneAfterA3DispatchesA4() {
        ready("running", "A3", head(2), head(3));
        when(irSnapshotMapper.authorizedModelInput("s1", "snapshot2")).thenReturn(true);
        assertEquals("A4", service.finishStage("s1", "A3", 4, false).getCurrentStage());
        var order = inOrder(sessionMapper, irSnapshotMapper, taskPublisher);
        order.verify(sessionMapper).lockForDecision("s1");
        order.verify(irSnapshotMapper).latestHeads("s1");
        order.verify(sessionMapper).update(any(), any());
        order.verify(taskPublisher).publishA4Task("s1");
    }

    @Test
    void stageDoneAfterA1DispatchesA2() {
        ready("running", "A1", head(0), head(1));
        assertEquals("A2", service.finishStage("s1", "A1", 2, false).getCurrentStage());
        verify(taskPublisher).publishA2Task("s1");
    }

    @Test
    void pauseIdempotentWhenAlreadyAtGate() {
        ready("paused", "gate1", head(1), head(2));
        var out = service.finishStage("s1", "A2", 3, false);
        assertEquals("paused", out.getPipelineStatus());
        assertEquals("gate1", out.getCurrentStage());
        verify(sessionMapper, never()).update(any(), any());
    }

    @Test
    void pauseSelfHealsFromOverwrittenStage() {
        ready("paused", "A2", head(1), head(2));
        var out = service.finishStage("s1", "A2", 3, false);
        assertEquals("paused", out.getPipelineStatus());
        assertEquals("gate1", out.getCurrentStage());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void lostCallbackRecoveredOnceWithLateCallbackAndDuplicateClick() {
        ready("running", "A3", head(2), head(3));
        when(irSnapshotMapper.authorizedModelInput("s1", "snapshot2")).thenReturn(true);
        var controller = new SessionController(service, null, mock(AuditRecorder.class), null, null);
        var req = new SessionController.ReconcileRequest("A3", 4);
        var result = controller.reconcile("s1", req, "u", "admin").data();
        assertEquals("A4", result.getCurrentStage());
        var late = new SessionController.FireEventRequest("STAGE_DONE", "A3", 4);
        assertEquals("A4", controller.fireEvent("s1", late, "u", "admin").data().getCurrentStage());
        assertThrows(ResponseStatusException.class, () -> controller.reconcile("s1", req, "u", "admin"));
        verify(taskPublisher, times(1)).publishA4Task("s1");
        verifyNoMoreInteractions(taskPublisher);
        verify(sessionMapper, times(1)).update(any(), any());
    }

    @Test
    void staleAndUnversionedResultsAreNotForwarded() {
        ready("running", "A2", head(1), head(2));
        assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A2", null, false));
        assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A2", 2, true));
        assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A4", 5, true));
        assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A5", 6, true));
        assertThrows(ResponseStatusException.class, () -> service.fireEvent("s1", PipelineEvent.STAGE_DONE));
        var ctrl = new SessionController(service, null, mock(AuditRecorder.class), null, null);
        var legacy = new SessionController.FireEventRequest("STAGE_DONE", null, null);
        assertThrows(ResponseStatusException.class, () -> ctrl.fireEvent("s1", legacy, "u", "admin"));
        verify(sessionMapper, never()).update(any(), any());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void noVersionRecoveryWhenSourceOrOutputInvalidOrDownstreamExists() {
        var invalid = head(1);
        invalid.setInvalidatedAt(OffsetDateTime.now());
        var userEdited = head(2);
        userEdited.setCreatedBy("user");
        var stale = head(2);
        org.springframework.test.util.ReflectionTestUtils.setField(stale, "createdAt",
                head(1).getCreatedAt().minusMinutes(1));
        for (var rows : List.of(List.of(head(1)), List.of(head(1), userEdited),
                List.of(invalid, head(2)), List.of(head(1), stale),
                List.of(head(1), head(2), head(3)))) {
            ready("running", "A2", rows.toArray(IrSnapshotEntity[]::new));
            assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A2", 3, true));
        }
        verify(sessionMapper, never()).update(any(), any());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void noRetryOrBypassOfGateThroughReconciliation() {
        for (String status : List.of("failed", "pending", "paused", "completed", "running")) {
            ready(status, "A3", head(2), head(3));  // 无当前 IR2 的审批，running 也必须拒绝
            assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A3", 4, true));
        }
        for (String gate : List.of("gate1", "gate2")) {
            ready("paused", gate, head(2), head(3));
            assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A3", 4, true));
            assertThrows(ResponseStatusException.class, () -> service.fireEvent("s1", PipelineEvent.RESUME));
            assertEquals(java.util.Set.of(), service.allowedEvents("s1").get("events"));
        }
        verify(sessionMapper, never()).update(any(), any());
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void forwardEditAndRevalidationReturnToReviewOnly() {
        var edited = head(2);
        edited.setCreatedBy("e1_forward");
        ready("paused", "A3", edited, head(3));
        var forward = service.finishStage("s1", "A3", 4, true);
        assertEquals("paused", forward.getPipelineStatus());
        assertEquals("A4", forward.getCurrentStage());
        ready("paused", "A4", edited, head(3), head(4));
        assertEquals("gate2", service.finishStage("s1", "A4", 5, true).getCurrentStage());
        verify(taskPublisher).publishA4Task("s1");
        verifyNoMoreInteractions(taskPublisher);
    }

    @Test
    void concurrentClaimLosesWithoutDispatch() {
        ready("running", "A1", head(0), head(1));
        when(sessionMapper.update(any(), any())).thenReturn(0);
        assertThrows(ResponseStatusException.class, () -> service.finishStage("s1", "A1", 2, true));
        verifyNoInteractions(taskPublisher);
    }

    @Test
    void publishFailurePropagatesForTransactionRollback() throws Exception {
        ready("running", "A1", head(0), head(1));
        doThrow(new IllegalStateException("broker down")).when(taskPublisher).publishA2Task("s1");
        assertThrows(IllegalStateException.class, () -> service.finishStage("s1", "A1", 2, true));
        assertTrue(SessionService.class.getMethod("finishStage", String.class, String.class,
                Integer.class, boolean.class).isAnnotationPresent(
                        org.springframework.transaction.annotation.Transactional.class));
        verify(taskPublisher, times(1)).publishA2Task("s1");
    }

    @Test
    void startMarksStageA1Immediately() {
        // 启动空窗修复（2026-09-19 用户反馈）：START 即落 current_stage=A1，不等 worker 回写
        when(sessionMapper.selectById("s1")).thenReturn(session("s1", "pending", null));
        when(sessionMapper.update(any(), any())).thenReturn(1);

        DesignSessionEntity out = service.fireEvent("s1", PipelineEvent.START);

        assertEquals(PipelineStatus.running.name(), out.getPipelineStatus());
        assertEquals("A1", out.getCurrentStage());
        ArgumentCaptor<DesignSessionEntity> patch = ArgumentCaptor.forClass(DesignSessionEntity.class);
        verify(sessionMapper).update(patch.capture(), any());
        assertEquals("A1", patch.getValue().getCurrentStage());
        verify(taskPublisher).publishA1Task("s1");
    }
    @Test
    void retryOfRejectedModelKeepsReviewId() {
        when(sessionMapper.selectById("s1")).thenReturn(session("s1", "failed", "A3"));
        when(sessionMapper.update(any(), any())).thenReturn(1);
        when(sessionMapper.pendingRework("s1", "A3", "IR2", "IR3")).thenReturn("r1");

        service.fireEvent("s1", PipelineEvent.RETRY);

        verify(taskPublisher).publishRework("s1", "A3", "r1");
        verify(taskPublisher, never()).publishA3Task("s1");
    }

    @Test void finalReceiptMustMatchApprovalAndDoesNotRegenerate() {
        ready("running","A5",head(1),head(2),head(3),head(4),head(5));
        assertThrows(ResponseStatusException.class,() -> service.finishStage("s1","A5",6,true));
        when(irSnapshotMapper.approvedDelivery("s1","snapshot2","snapshot3","snapshot4")).thenReturn(true);
        assertEquals("completed", service.finishStage("s1","A5",6,true).getPipelineStatus());
        assertEquals("completed", service.finishStage("s1","A5",6,false).getPipelineStatus());
        verify(sessionMapper,times(1)).update(any(),any());
        verifyNoInteractions(taskPublisher);
    }

    @Test void userResumeRequeuesOnlyOutsideManagedPauses() {
        for (String stage : List.of("A3","A4")) {
            ready("paused",stage);
            assertThrows(ResponseStatusException.class,() -> service.fireEvent("s1",PipelineEvent.RESUME));
            ready("running",stage);
            assertEquals(java.util.Set.of(),service.allowedEvents("s1").get("events"));
            assertThrows(ResponseStatusException.class,() -> service.fireEvent("s1",PipelineEvent.PAUSE));
        }
        ready("paused","A1",head(0));
        assertEquals("running",service.fireEvent("s1",PipelineEvent.RESUME).getPipelineStatus());
        verify(taskPublisher).publishA1Task("s1");
        verifyNoMoreInteractions(taskPublisher);
    }

    @Test void unversionedReviewCannotCommit() {
        var reviews = mock(com.sonarcad.workflow.session.ReviewService.class);
        var ctrl = new com.sonarcad.workflow.web.ReviewController(reviews, mock(AuditRecorder.class));
        for (String gate : List.of("gate1","gate2","knowledge")) {
            var body = new com.sonarcad.workflow.web.ReviewController.DecideRequest(
                "approved",null,null,null,gate.equals("gate2")?2:null,null,null,null);
            assertThrows(ResponseStatusException.class, () -> ctrl.decide("s1",gate,body,"user"));
        }
        verifyNoInteractions(reviews);
    }

    @Test void staleFailuresCannotUndoANewerGeneration() {
        ready("running","A2",head(1));
        assertThrows(ResponseStatusException.class,() -> service.failStage("s1","A2","older"));
        assertThrows(ResponseStatusException.class,() -> service.failStage("s1","A1","snapshot1"));
        ready("running","A2",head(1),head(2));
        assertThrows(ResponseStatusException.class,() -> service.failStage("s1","A2","snapshot1"));
        verify(sessionMapper,never()).update(any(),any());
        ready("running","A2",head(1));
        assertEquals("failed",service.failStage("s1","A2","snapshot1").getPipelineStatus());
    }
}
