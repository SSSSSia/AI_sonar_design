package com.sonarcad.workflow.web;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.server.ResponseStatusException;

import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class DesignerPreferencesControllerTest {
    final JdbcTemplate db = mock(JdbcTemplate.class);
    final DesignerPreferencesController api = new DesignerPreferencesController(db);
    final String user = UUID.randomUUID().toString();

    @Test void defaultHasNoSideEffects() {
        assertEquals(new DesignerPreferencesController.Settings("pdf", false, false, 0),
                api.load(user.replace("-", "")).data());
    }

    @Test void requiresOwner() {
        assertEquals(401, assertThrows(ResponseStatusException.class, () -> api.load(null)).getStatusCode().value());
        assertThrows(ResponseStatusException.class, () -> api.save("invalid", null));
        verifyNoInteractions(db);
    }

    @Test void onlyInterfaceChoicesNoParametersOrOtherUsers() {
        var fields = new ObjectMapper().createObjectNode().put("version", 0).put("reportFormat", "pdf")
                .put("expandEvidence", true).put("expandTrace", false);
        for (var invalid : java.util.List.of(fields.deepCopy().put("userId", user),
                fields.deepCopy().put("spacing", 12), fields.deepCopy().put("expandTrace", 0),
                fields.deepCopy().put("version", -1), fields.deepCopy().put("version", 1.5),
                fields.deepCopy().put("reportFormat", "html"), fields.deepCopy().put("skipApproval", true))) {
            assertThrows(IllegalArgumentException.class, () -> api.save(user, invalid));
        }
        assertThrows(IllegalArgumentException.class, () -> api.save(user, null));
        verifyNoInteractions(db);
    }

    @Test void missingVersionNeverInsertsOverAnotherSave() {
        var body = new ObjectMapper().createObjectNode().put("version", 10).put("reportFormat", "docx")
                .put("expandEvidence", false).put("expandTrace", true);
        assertEquals(409, assertThrows(ResponseStatusException.class,
                () -> api.save(user, body)).getStatusCode().value());
    }
}
