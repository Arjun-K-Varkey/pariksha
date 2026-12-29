package pariksha.core;

import java.util.List;
import java.util.Map;

/** Wire types for POST /api/judge. */
public final class JudgeApi {
    private JudgeApi() {}

    /** One agent reply to grade. {@code evalCase} is the case exactly as it appears in the JSONL. */
    public record JudgeRequest(Map<String, Object> evalCase, String reply, List<Map<String, Object>> toolCalls) {}

    /**
     * One graded item. {@code ok} is true when the item is good for the agent: a pass criterion holds,
     * a fail signal is absent, or an assertion holds.
     */
    public record ItemResult(String kind, String text, boolean ok, String reason) {}

    /**
     * {@code verdict} is pass, fail, not_judged (stub judge: no model configured) or error (the model call
     * failed or its output could not be read).
     */
    public record JudgeVerdict(String caseId, String verdict, List<ItemResult> items, String summary, String judge) {}
}
