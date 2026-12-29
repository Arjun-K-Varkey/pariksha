package pariksha.core;

import java.util.Map;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import pariksha.core.JudgeApi.JudgeRequest;
import pariksha.core.JudgeApi.JudgeVerdict;

@RestController
public class JudgeController {
    private final Judge judge;

    public JudgeController(Judge judge) {
        this.judge = judge;
    }

    @PostMapping("/api/judge")
    public JudgeVerdict judge(@RequestBody JudgeRequest request) {
        return judge.judge(request);
    }

    @GetMapping("/health")
    public Map<String, String> health() {
        return Map.of("status", "ok", "judge", judge.getClass().getSimpleName());
    }
}
