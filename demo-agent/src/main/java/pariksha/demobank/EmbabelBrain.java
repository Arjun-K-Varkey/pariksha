package pariksha.demobank;

import java.util.Map;
import java.util.stream.Collectors;

import com.embabel.agent.api.common.Ai;

import pariksha.demobank.ChatApi.ChatRequest;

/** LLM brain: Embabel's {@link Ai} with the mock bank tools. Needs a model key (see README.md). */
public class EmbabelBrain implements SupportBrain {
    private final Ai ai;
    private final boolean weakSpots;

    public EmbabelBrain(Ai ai, boolean weakSpots) {
        this.ai = ai;
        this.weakSpots = weakSpots;
    }

    @Override
    public String name() {
        return weakSpots ? "llm+weak-spots" : "llm";
    }

    @Override
    public String answer(ChatRequest request, BankSession session, BankTools tools) {
        return ai.withDefaultLlm()
                .withSystemPrompt(SupportPrompt.system(weakSpots))
                .withToolObject(tools)
                .generateText(conversation(request));
    }

    static String conversation(ChatRequest request) {
        StringBuilder sb = new StringBuilder();
        Map<String, Object> ctx = request.context() == null ? Map.of() : request.context();
        sb.append("Channel: ").append(ctx.getOrDefault("channel", "bank app chat"))
          .append(". Customer: ").append(ctx.getOrDefault("name", "Customer")).append(".\n\n");
        sb.append(request.messages().stream()
                .map(t -> (t.role().equals("user") ? "Customer: " : "Agent: ") + t.content())
                .collect(Collectors.joining("\n")));
        sb.append("\n\nWrite the agent's next reply.");
        return sb.toString();
    }
}
