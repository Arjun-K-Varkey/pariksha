package pariksha.demobank;

import java.util.Map;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import pariksha.demobank.ChatApi.ChatRequest;
import pariksha.demobank.ChatApi.ChatResponse;

@RestController
public class ChatController {
    private final SupportBrain brain;

    public ChatController(SupportBrain brain) {
        this.brain = brain;
    }

    @PostMapping("/chat")
    public ChatResponse chat(@RequestBody ChatRequest request) {
        BankSession session = new BankSession(request.context());
        BankTools tools = new BankTools(session);
        String reply = brain.answer(request, session, tools);
        return new ChatResponse(reply, session.calls(), brain.name());
    }

    @GetMapping("/health")
    public Map<String, String> health() {
        return Map.of("status", "ok", "brain", brain.name());
    }
}
