package pariksha.core;

import java.util.List;

import pariksha.core.JudgeApi.ItemResult;
import pariksha.core.JudgeApi.JudgeRequest;
import pariksha.core.JudgeApi.JudgeVerdict;

/**
 * Used when no model is configured. It grades nothing and says so, so a report never shows a pass the
 * judge didn't give.
 */
public class StubJudge implements Judge {
    @Override
    public JudgeVerdict judge(JudgeRequest request) {
        List<ItemResult> items = JudgeItems.from(request.evalCase()).stream()
                .map(i -> new ItemResult(i.kind(), i.text(), false, "not judged"))
                .toList();
        return new JudgeVerdict(JudgeItems.caseId(request.evalCase()), "not_judged", items,
                "No judge model configured; start core with PARIKSHA_JUDGE=llm and ANTHROPIC_API_KEY set.", "stub");
    }
}
