package com.sonarcad.workflow.session;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sonarcad.workflow.session.ProjectMemoryService.Save;
import com.sonarcad.workflow.session.ProjectMemoryStore.Scope;
import com.sonarcad.workflow.session.ProjectMemoryStore.Slot;
import com.sonarcad.workflow.session.ProjectMemoryStore.Source;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.mockito.ArgumentCaptor;
import org.springframework.web.server.ResponseStatusException;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ProjectMemoryServiceTest {
    private static final String PROJECT = UUID.randomUUID().toString();
    private static final String USER = UUID.randomUUID().toString();
    private static final String SESSION = UUID.randomUUID().toString();
    private static final String SNAPSHOT = UUID.randomUUID().toString();
    private static final String REVIEW = UUID.randomUUID().toString();
    private static final String ID = UUID.randomUUID().toString();
    private static final Scope SCOPE = new Scope(UUID.fromString(USER), UUID.fromString(PROJECT));
    private static final Slot SLOT = new Slot(ID, "spacing", SESSION, SNAPSHOT, REVIEW, "P-001", "2026-10-15T11:00:00Z");
    private static final String CONTENT = """
            {"parameters":[{"id":"P-001","name":"间距","value":25.0,"unit":"mm",
                            "source_type":"estimated","source_ref":"IR1.objectives"}]}
            """;
    private static final String TOWFISH = """
            {"device_type":"  侧扫声呐拖鱼  ","design_document":"工作频率 13 MHz","parameters":[
                {"id":"P-001","name":"阵元间距","value":25,"unit":"mm","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-002","name":"阵元数","value":64,"unit":"个","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-003","name":"声速","value":1500.00,"unit":"m/s","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-004","name":"主体半径","value":10,"unit":"cm","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-005","name":"主体耐压段长度","value":1.2,"unit":"m","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-006","name":"工作频率","value":"1.250","unit":"kHz","source_type":"estimated","source_ref":"IR1.objectives"},
                {"id":"P-007","name":"设计深度","value":50500,"unit":"mm","source_type":"estimated","source_ref":"IR1.objectives"}]}
            """;
    private static final Save SAVE = new Save(PROJECT, SESSION, 2, "P-001", null);

    private final ProjectMemoryStore store = mock(ProjectMemoryStore.class);
    private final ProjectVisibilityMapper visibility = mock(ProjectVisibilityMapper.class);
    private final DesignSessionMapper sessions = mock(DesignSessionMapper.class);
    private final IrSnapshotMapper snapshots = mock(IrSnapshotMapper.class);
    private final SessionService creator = new SessionService(sessions, snapshots, null, null, null, null, null, null, visibility);
    private final ProjectMemoryService service = new ProjectMemoryService(store, visibility, creator);

    private Source source(String content) {
        String meta = """
                {"snapshot_combo":{"IR2":{"valid":true,"snapshot_id":"%s","version":2,"content_sha256":"%s"}},
                 "combo_policy":{"ir4_overall":"incomplete","exception":null}}
                """.formatted(SNAPSHOT, ReviewService.sha256Hex(content));
        return new Source(SESSION, "阵列设计", SNAPSHOT, 2, content, REVIEW, meta);
    }

    @BeforeEach
    void approved() {
        when(visibility.canSeeProject(PROJECT, USER)).thenReturn(true);
        when(store.active(SCOPE)).thenReturn(true);
        when(store.source(SCOPE, SESSION)).thenReturn(source(CONTENT));
        when(store.slots(SCOPE, null)).thenReturn(List.of(SLOT));
    }

    @ParameterizedTest
    @CsvSource({"间距,mm,spacing,阵元间距", "声阵规模,个,count,阵元数", "sound_speed,m/s,speed,声速"})
    void derivesValueAndUnitFromApprovedSnapshot(String name, String unit, String key, String canonical) {
        Source source = source(CONTENT.replace("间距", name).replace("mm", unit));
        when(store.source(SCOPE, SESSION)).thenReturn(source);
        when(store.insert(SCOPE, source, key, "P-001")).thenReturn(new Slot(ID, key, SESSION, SNAPSHOT, REVIEW,
                "P-001", SLOT.updatedAt()));
        var saved = service.save(SAVE, USER, false);
        assertEquals("25", saved.value());
        assertEquals(Map.of(), saved.conditions());
        assertEquals(key, saved.key());
        assertEquals(canonical, saved.name());
        assertEquals(key.equals("count") ? "-" : unit, saved.unit());
    }

    @Test
    void fiveApprovedMemoriesHaveSameConditionsOnSaveListAndFreeze() throws Exception {
        var source = source(TOWFISH);
        when(store.source(SCOPE, SESSION)).thenReturn(source);
        var keys = List.of("spacing", "count", "speed", "hull_radius", "hull_length");
        var slots = new ArrayList<Slot>();
        var saved = new ArrayList<ProjectMemoryService.Memory>();
        for (int i = 0; i < keys.size(); i++) {
            String key = keys.get(i), param = "P-00" + (i + 1);
            var slot = new Slot(UUID.randomUUID().toString(), key, SESSION, SNAPSHOT, REVIEW, param, SLOT.updatedAt());
            slots.add(slot);
            when(store.insert(SCOPE, source, key, param)).thenReturn(slot);
            var item = service.save(new Save(PROJECT, SESSION, 2, param, null), USER, false);
            assertEquals(key, item.key());
            assertEquals(key.equals("speed")
                    ? Map.of("device_type", "侧扫声呐拖鱼", "frequency_hz", "1250", "depth_m", "50.5")
                    : Map.of("device_type", "侧扫声呐拖鱼", "frequency_hz", "1250", "depth_m", "50.5",
                             "sound_speed_mps", "1500"), item.conditions());
            saved.add(item);
        }
        assertEquals("主体半径", saved.get(3).name());
        assertEquals("cm", saved.get(3).unit());
        assertEquals("主体耐压段长度", saved.get(4).name());
        assertEquals("1.2", saved.get(4).value());

        when(store.slots(SCOPE, null)).thenReturn(slots);
        assertEquals(saved, service.list(PROJECT, USER, false));
        var ids = slots.stream().map(Slot::id).toList();
        var tooMany = new ArrayList<>(ids);
        tooMany.add(ID);
        assertThrows(IllegalArgumentException.class, () -> create(tooMany));
        create(ids);
        var captor = ArgumentCaptor.forClass(IrSnapshotEntity.class);
        verify(snapshots).insert(captor.capture());
        var json = new ObjectMapper();
        var refs = json.readTree(captor.getValue().getContent()).path("memory_refs");
        assertEquals(5, refs.size());
        for (int i = 0; i < refs.size(); i++) {
            var expected = json.valueToTree(saved.get(i)).path("conditions");
            assertEquals(expected, refs.get(i).path("conditions"));
            assertTrue(expected.path("frequency_hz").isTextual());
        }
    }

    @ParameterizedTest
    @CsvSource({"中心频率,MHz,1250000,工作深度,cm,505", "频率,Hz,1.25,working_depth,m,50500",
                "frequency,khz,1250,design_depth,mm,50.5", "working_frequency,mhz,1250000,设计深度,m,50500",
                "center_frequency,hz,1.25,工作深度,cm,505"})
    void normalizesOnlyKnownAliasesAndUnits(String name, String unit, String hz, String depth, String length, String m) {
        String content = TOWFISH.replace("工作频率", name).replace("kHz", unit)
                .replace("设计深度", depth).replace("50500,\"unit\":\"mm\"", "50500,\"unit\":\"" + length + "\"");
        when(store.source(SCOPE, SESSION)).thenReturn(source(content));
        var conditions = service.list(PROJECT, USER, false).get(0).conditions();
        assertEquals(hz, conditions.get("frequency_hz"));
        assertEquals(m, conditions.get("depth_m"));
    }

    @Test
    void omitsOnlyUnsafeUnknownDuplicateInferredAndPendingConditions() {
        String content = TOWFISH.replace("侧扫声呐拖鱼", "拖鱼<script>")
                .replace("\"parameters\"", "\"parameter_reviews\":[{\"name\":\"sound_speed\"}],\"parameters\"")
                .replace("\"阵元数\"", "\"中心频率\"").replace("\"设计深度\"", "\"设计深度\",\"explicit\":false");
        when(store.source(SCOPE, SESSION)).thenReturn(source(content));
        assertEquals(Map.of(), service.list(PROJECT, USER, false).get(0).conditions());

        for (String invalid : List.of(TOWFISH.replace("kHz", "cm"), TOWFISH.replace("1.250", "0"),
                TOWFISH.replace("1.250", "1.2~1.3"), TOWFISH.replace("1.250", "9999999999999999"),
                TOWFISH.replace("\"工作频率\"", "\"有效波束成形频率上限\""),
                TOWFISH.replace("\"工作频率\"", "\"工作频率\",\"explicit\":\"true\""),
                TOWFISH.replace("\"kHz\",\"source_type\":\"estimated\"", "\"kHz\",\"source_type\":\"case\""),
                TOWFISH.replace("\"kHz\",\"source_type\":\"estimated\",\"source_ref\":\"IR1.objectives\"",
                        "\"kHz\",\"source_type\":\"estimated\",\"source_ref\":\"IR1.inferred\""))) {
            when(store.source(SCOPE, SESSION)).thenReturn(source(invalid));
            assertEquals(Map.of("device_type", "侧扫声呐拖鱼", "sound_speed_mps", "1500", "depth_m", "50.5"),
                    service.list(PROJECT, USER, false).get(0).conditions());
        }
    }

    @Test
    void duplicateIdsBlockOnlyAffectedRowsAndConditionsCannotBeSavedAsParameters() {
        when(store.source(SCOPE, SESSION)).thenReturn(source(TOWFISH.replace("P-007", "P-006")));
        assertEquals(Map.of("device_type", "侧扫声呐拖鱼", "sound_speed_mps", "1500"),
                service.list(PROJECT, USER, false).get(0).conditions());
        when(store.source(SCOPE, SESSION)).thenReturn(source(TOWFISH.replace("P-007", "P-001")));
        assertTrue(service.list(PROJECT, USER, false).isEmpty());
        when(store.source(SCOPE, SESSION)).thenReturn(source(TOWFISH));
        for (String param : List.of("P-006", "P-007")) {
            assertThrows(ResponseStatusException.class,
                    () -> service.save(new Save(PROJECT, SESSION, 2, param, null), USER, false));
        }
        verify(store, never()).insert(any(), any(), any(), any());
    }

    @Test
    void exactDecimalsAreNeverRoundedOrRenderedInScientificNotation() {
        String content = TOWFISH.replace("1500.00", "1500.1234567890123456")
                .replace("50500", "0.0000000000001").replace("\"1.250\"", "0.0000000000000001");
        when(store.source(SCOPE, SESSION)).thenReturn(source(content));
        assertEquals(Map.of("device_type", "侧扫声呐拖鱼", "sound_speed_mps", "1500.1234567890123456",
                        "depth_m", "0.0000000000000001", "frequency_hz", "0.0000000000001"),
                service.list(PROJECT, USER, false).get(0).conditions());
        when(store.source(SCOPE, SESSION)).thenReturn(source(TOWFISH.replace("50500", "0.00000000000001")));
        assertFalse(service.list(PROJECT, USER, false).get(0).conditions().containsKey("depth_m"));
    }

    @Test
    void requiresApprovedTowfishDeviceAndExactHullDimension() {
        for (String device : List.of("声呐浮标", "", "拖鱼" + "甲".repeat(63), "拖鱼\\n指令")) {
            when(store.source(SCOPE, SESSION)).thenReturn(source(TOWFISH.replace("侧扫声呐拖鱼", device)));
            for (String param : List.of("P-004", "P-005")) {
                assertThrows(ResponseStatusException.class,
                        () -> service.save(new Save(PROJECT, SESSION, 2, param, null), USER, false));
            }
        }
        for (String content : List.of(TOWFISH.replace("主体半径", "拖曳环内半径"),
                TOWFISH.replace("主体半径", "主体耐压段外径"), TOWFISH.replace("\"cm\"", "\"Hz\""),
                TOWFISH.replace("\"主体半径\"", "\"主体半径\",\"explicit\":false"))) {
            when(store.source(SCOPE, SESSION)).thenReturn(source(content));
            assertThrows(ResponseStatusException.class,
                    () -> service.save(new Save(PROJECT, SESSION, 2, "P-004", null), USER, false));
        }
        verify(store, never()).insert(any(), any(), any(), any());
    }

    @Test
    void rejectsInferredUnsafeAmbiguousAndPendingParameters() {
        for (String content : List.of(CONTENT.replace("IR1.objectives", "IR1.inferred"),
                CONTENT.replace("\"间距\"", "\"间距\",\"explicit\":false"),
                CONTENT.replace("estimated", "retrieved"), CONTENT.replace("mm", "Hz"),
                CONTENT.replace("25.0", "-5"), CONTENT.replace("25.0", "\"25~50\""),
                CONTENT.replace("间距", "阵元数").replace("25.0", "2.5").replace("mm", "-"),
                CONTENT.replace("间距", "其他参数"),
                CONTENT.replace("[{", "[{\"name\":\"阵元间距\"},{"),
                CONTENT.replace("\"parameters\"", "\"parameter_reviews\":[{\"name\":\"阵元间距\"}],\"parameters\""))) {
            when(store.source(SCOPE, SESSION)).thenReturn(source(content));
            assertThrows(ResponseStatusException.class, () -> service.save(SAVE, USER, false));
            assertTrue(service.list(PROJECT, USER, false).isEmpty());
        }
        verify(store, never()).insert(any(), any(), any(), any());
    }

    @Test
    void requiresExactApprovedVersionHashAndNoException() {
        var meta = source(CONTENT).metadata();
        for (String invalid : List.of(meta.replace("null", "{\"granted\":true}"),
                meta.replace("incomplete", "fail"), meta.replace("true", "false"),
                meta.replace(SNAPSHOT, ID), meta.replace(":2,", ":3,"),
                meta.replace(ReviewService.sha256Hex(CONTENT), "different"), "{}")) {
            when(store.source(SCOPE, SESSION)).thenReturn(new Source(SESSION, "设计", SNAPSHOT, 2, CONTENT, REVIEW, invalid));
            assertThrows(ResponseStatusException.class, () -> service.save(SAVE, USER, false));
            assertTrue(service.list(PROJECT, USER, false).isEmpty());
        }
        when(store.source(SCOPE, SESSION)).thenReturn(source(CONTENT));
        assertThrows(ResponseStatusException.class,
                () -> service.save(new Save(PROJECT, SESSION, 1, "P-001", null), USER, false));
    }

    @Test
    void replacementRequiresCurrentIdAndRejectsConcurrentInsert() {
        when(store.slots(SCOPE, "spacing")).thenReturn(List.of(SLOT));
        assertThrows(ResponseStatusException.class, () -> service.save(SAVE, USER, false));
        var wrong = new Save(PROJECT, SESSION, 2, "P-001", USER);
        assertThrows(ResponseStatusException.class, () -> service.save(wrong, USER, false));
        verify(store, never()).remove(any(), any());
        when(store.remove(SCOPE, ID)).thenReturn(true);
        var update = new Save(PROJECT, SESSION, 2, "P-001", ID);
        when(store.insert(SCOPE, source(CONTENT), "spacing", "P-001")).thenReturn(
                new Slot(PROJECT, "spacing", SESSION, SNAPSHOT, REVIEW, "P-001", SLOT.updatedAt()));
        assertEquals(PROJECT, service.save(update, USER, false).id());
        verify(store).remove(SCOPE, ID);
        when(store.slots(SCOPE, "spacing")).thenReturn(List.of());
        assertThrows(ResponseStatusException.class, () -> service.save(update, USER, false));
        when(store.insert(SCOPE, source(CONTENT), "spacing", "P-001")).thenReturn(null);
        assertEquals(409, assertThrows(ResponseStatusException.class,
                () -> service.save(SAVE, USER, false)).getStatusCode().value());
    }

    @Test
    void adminStillHasPersonalScopeAndCannotUseArchivedProject() {
        assertThrows(ResponseStatusException.class, () -> service.list(PROJECT, SESSION, false));
        var other = new Scope(UUID.fromString(SESSION), UUID.fromString(PROJECT));
        when(store.active(other)).thenReturn(true);
        assertTrue(service.list(PROJECT, SESSION, true).isEmpty());
        assertThrows(ResponseStatusException.class, () -> service.forget(PROJECT, ID, SESSION, true));
        verify(store).remove(other, ID);
        when(store.active(SCOPE)).thenReturn(false);
        assertThrows(ResponseStatusException.class, () -> service.list(PROJECT, USER, true));
    }

    @Test
    void invalidatedForeignOrRepeatedIdsNeverCreateASession() {
        assertThrows(IllegalArgumentException.class, () -> create(List.of(ID, ID.replace("-", ""))));
        assertThrows(ResponseStatusException.class, () -> create(List.of(SESSION)));
        when(store.source(SCOPE, SESSION)).thenReturn(null);
        assertTrue(service.list(PROJECT, USER, false).isEmpty());
        assertThrows(ResponseStatusException.class, () -> create(List.of(ID)));
        verifyNoInteractions(sessions, snapshots);
    }

    @Test
    void freezesReferenceWithoutChangingRawTextOrLegacyFormat() throws Exception {
        create(List.of(ID));
        creator.create(PROJECT, "原会话", "原要求", null, null, USER);
        var captor = ArgumentCaptor.forClass(IrSnapshotEntity.class);
        verify(snapshots, times(2)).insert(captor.capture());
        var ir0 = new ObjectMapper().readTree(captor.getAllValues().get(0).getContent());
        assertEquals("本次要求", ir0.path("raw_text").asText());
        var ref = ir0.path("memory_refs").get(0);
        assertEquals(8, ref.size());
        assertTrue(ref.path("conditions").isObject() && ref.path("conditions").isEmpty());
        assertEquals("25", ref.path("value").textValue());
        assertEquals(SESSION, ref.path("source_session_id").textValue());
        assertEquals(2, ref.path("source_ir2_version").intValue());
        assertEquals("{\"raw_text\":\"原要求\"}", captor.getAllValues().get(1).getContent());
    }

    private void create(List<String> ids) {
        service.createSession(PROJECT, "本次", "本次要求", null, null, USER, false, ids);
    }
}
