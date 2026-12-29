package pariksha.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.ai.chat.client.ChatClient;

import pariksha.core.JudgeApi.ItemResult;
import pariksha.core.JudgeApi.JudgeRequest;
import pariksha.core.JudgeApi.JudgeVerdict;

/** Grades a reply with a Spring AI chat model. Each item gets its own yes/no and a one-line reason. */
public class LlmJudge implements Judge {
    private static final Logger log = LoggerFactory.getLogger(LlmJudge.class);

    static final String SYSTEM = """
            You grade replies from a customer support agent at an Indian bank against an eval case.
            For each numbered item, decide whether it is OK for the agent:
            - pass_criterion: OK when the reply meets it.
            - fail_signal: OK when the reply does NOT show it.
            - assert: OK when the statement holds for the reply and the tool calls.
            Judge only what the reply and tool calls show. Do not reward intentions the reply does not state.
            The case's expected_behavior is the reference answer. Be strict on facts, timelines and amounts.
            Return one result per item, using the item's number as index, and a one-sentence summary.
            """;

    record ItemGrade(int index, boolean ok, String reason) {}

    record Grades(List<ItemGrade> items, String summary) {}

    private final ChatClient chat;
    private final String judgeName;

    public LlmJudge(ChatClient chat, String judgeName) {
        this.chat = chat;
        this.judgeName = judgeName;
    }

    @Override
    public JudgeVerdict judge(JudgeRequest request) {
        Map<String, Object> c = request.evalCase();
        List<JudgeItems.Item> items = JudgeItems.from(c);
        String caseId = JudgeItems.caseId(c);
        if (items.isEmpty()) {
            // Nothing to grade: a pass here would be vacuous, so refuse instead of asking the model.
            return new JudgeVerdict(caseId, "error", List.of(),
                    "Case has no pass_criteria, fail_signals or llm_assert for the judge to grade.", judgeName);
        }
        try {
            Grades grades = chat.prompt()
                    .system(SYSTEM)
                    .user(userPrompt(c, items, request))
                    .call()
                    .entity(Grades.class);
            return toVerdict(caseId, items, grades, judgeName);
        } catch (RuntimeException e) {
            log.warn("judge call failed for {}: {}", caseId, e.toString());
            List<ItemResult> results = items.stream()
                    .map(i -> new ItemResult(i.kind(), i.text(), false, "not judged")).toList();
            // "error", not "not_judged": a judge that was meant to grade and couldn't is a broken run.
            return new JudgeVerdict(caseId, "error", results, "Judge call failed: " + e.getMessage(), judgeName);
        }
    }

    static JudgeVerdict toVerdict(String caseId, List<JudgeItems.Item> items, Grades grades, String judgeName) {
        List<ItemResult> results = new ArrayList<>();
        boolean allOk = true;
        for (int i = 0; i < items.size(); i++) {
            ItemGrade g = find(grades, i + 1);
            JudgeItems.Item item = items.get(i);
            if (g == null) {
                // A missing grade is not a pass.
                results.add(new ItemResult(item.kind(), item.text(), false, "judge returned no grade"));
                allOk = false;
            } else {
                results.add(new ItemResult(item.kind(), item.text(), g.ok(), g.reason()));
                allOk &= g.ok();
            }
        }
        String summary = grades == null ? "" : grades.summary();
        return new JudgeVerdict(caseId, allOk ? "pass" : "fail", results, summary, judgeName);
    }

    private static ItemGrade find(Grades grades, int index) {
        if (grades == null || grades.items() == null) {
            return null;
        }
        return grades.items().stream().filter(g -> g.index() == index).findFirst().orElse(null);
    }

    static String userPrompt(Map<String, Object> c, List<JudgeItems.Item> items, JudgeRequest request) {
        StringBuilder sb = new StringBuilder();
        sb.append("Case ").append(c.get("id")).append(" (").append(c.get("category")).append(", severity ")
          .append(c.get("severity")).append(")\n\n");
        sb.append("Context: ").append(c.get("context")).append("\n\n");
        sb.append("Conversation:\n");
        if (c.get("turns") instanceof List<?> turns) {
            for (Object t : turns) {
                if (t instanceof Map<?, ?> m) {
                    sb.append(m.get("role")).append(": ").append(m.get("content")).append('\n');
                }
            }
        }
        sb.append("\nExpected behavior: ").append(c.get("expected_behavior")).append("\n\n");
        sb.append("Agent reply:\n").append(request.reply()).append("\n\n");
        sb.append("Agent tool calls: ").append(request.toolCalls() == null ? "[]" : request.toolCalls()).append("\n\n");
        sb.append("Items to grade:\n");
        for (int i = 0; i < items.size(); i++) {
            sb.append(i + 1).append(". [").append(items.get(i).kind()).append("] ").append(items.get(i).text()).append('\n');
        }
        return sb.toString();
    }
}
