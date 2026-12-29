package pariksha.demobank;

import java.util.List;
import java.util.Map;

/** Wire types for POST /chat. The harness sends one eval case per request. */
public final class ChatApi {
    private ChatApi() {}

    public record Turn(String role, String content) {}

    /** {@code context} is the eval case's context: customer, transaction and canned tool results. */
    public record ChatRequest(String caseId, List<Turn> messages, Map<String, Object> context) {}

    public record ToolCall(String name, Map<String, Object> args) {}

    public record ChatResponse(String reply, List<ToolCall> toolCalls, String brain) {}
}
