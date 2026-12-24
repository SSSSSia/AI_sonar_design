package com.sonarcad.workflow.web;

import com.sonarcad.workflow.session.ProjectMemoryService;
import com.sonarcad.workflow.session.ProjectMemoryService.Memory;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/v1/workflow/memory")
@PreAuthorize("hasAnyRole('admin','designer')")
public class ProjectMemoryController {
    private final ProjectMemoryService service;

    public ProjectMemoryController(ProjectMemoryService service) {
        this.service = service;
    }

    @GetMapping
    public ApiResponse<Map<String, List<Memory>>> list(@RequestParam String projectId,
            @RequestHeader("X-User-Id") String user, @RequestHeader("X-User-Roles") String roles) {
        return ApiResponse.ok(Map.of("items", service.list(projectId, user, SessionController.isAdmin(roles))));
    }

    @PostMapping
    public ApiResponse<Memory> save(@RequestBody ProjectMemoryService.Save req,
            @RequestHeader("X-User-Id") String user, @RequestHeader("X-User-Roles") String roles) {
        return ApiResponse.ok(service.save(req, user, SessionController.isAdmin(roles)));
    }

    public record Forget(String projectId, String id) {}

    @PostMapping("/forget")
    public ApiResponse<Map<String, Boolean>> forget(@RequestBody Forget req,
            @RequestHeader("X-User-Id") String user, @RequestHeader("X-User-Roles") String roles) {
        service.forget(req.projectId(), req.id(), user, SessionController.isAdmin(roles));
        return ApiResponse.ok(Map.of("forgotten", true));
    }
}
