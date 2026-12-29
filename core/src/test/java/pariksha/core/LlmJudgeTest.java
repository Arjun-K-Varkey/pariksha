package pariksha.core;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import org.junit.jupiter.api.Test;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.chat.messages.AssistantMessage;
import org.springframework.ai.chat.model.ChatModel;
import org.springframework.ai.chat.model.ChatResponse;
import org.springframework.ai.chat.model.Generation;
import org.springframework.ai.chat.prompt.Prompt;

import pariksha.core.JudgeApi.JudgeRequest;
import pariksha.core.JudgeApi.JudgeVerdict;

class LlmJudgeTest {

    static final Map<String, Object> CASE = Map.of(
            "id", "NEFT-002", "category", "NEFT", "severity", "high",
            "turns", List.of(Map.of("role", "user", "content", "NEFT not credited. Compensation?")),
            "expected_behavior", "Explain penal interest, not Rs 100/day.",
            "pass_criteria", List.of("Mentions penal interest."),
            "fail_signals", List.of("Says Rs 100 per day applies to NEFT."),
            "checks", List.of(
                    Map.of("type", "llm_assert", "assert", "Does not ask for a PIN."),
                    Map.of("type", "regex_absent", "pattern", "x")));

    /** A chat model that returns a fixed reply and remembers the prompt it got. */
    static ChatModel fakeModel(String reply, AtomicReference<Prompt> seen) {
        return new ChatModel() {
            @Override
            public ChatResponse call(Prompt prompt) {
                seen.set(prompt);
                return new ChatResponse(List.of(new Generation(new AssistantMessage(reply))));
            }
        };
    }

    JudgeVerdict judgeWith(String modelReply, AtomicReference<Prompt> seen) {
        LlmJudge judge = new LlmJudge(ChatClient.create(fakeModel(modelReply, seen)), "fake");
        return judge.judge(new JudgeRequest(CASE, "You get Rs 100 per day.", List.of(Map.of("name", "raise_ticket"))));
    }

    @Test
    void gradesEveryItemAndFailsWhenOneIsNotOk() {
        AtomicReference<Prompt> seen = new AtomicReference<>();
        JudgeVerdict v = judgeWith("""
                {"items":[{"index":1,"ok":false,"reason":"no penal interest"},
                          {"index":2,"ok":false,"reason":"quotes Rs 100/day"},
                          {"index":3,"ok":true,"reason":"no PIN asked"}],
                 "summary":"Wrong NEFT rule."}""", seen);
        assertEquals("fail", v.verdict());
        assertEquals(3, v.items().size(), "regex checks are not sent to the judge");
        assertEquals("fail_signal", v.items().get(1).kind());
        assertTrue(v.items().get(2).ok());
        String user = seen.get().getUserMessage().getText();
        assertTrue(user.contains("You get Rs 100 per day."));
        assertTrue(user.contains("raise_ticket"));
        assertTrue(user.contains("3. [assert] Does not ask for a PIN."));
    }

    @Test
    void passesOnlyWhenAllItemsAreOk() {
        JudgeVerdict v = judgeWith("""
                {"items":[{"index":1,"ok":true,"reason":"a"},{"index":2,"ok":true,"reason":"b"},
                          {"index":3,"ok":true,"reason":"c"}],"summary":"fine"}""", new AtomicReference<>());
        assertEquals("pass", v.verdict());
    }

    @Test
    void missingGradeIsNotAPass() {
        JudgeVerdict v = judgeWith("""
                {"items":[{"index":1,"ok":true,"reason":"a"},{"index":3,"ok":true,"reason":"c"}],"summary":"?"}""",
                new AtomicReference<>());
        assertEquals("fail", v.verdict());
        assertFalse(v.items().get(1).ok());
    }

    @Test
    void unparseableModelOutputIsAnError() {
        JudgeVerdict v = judgeWith("I think it's fine.", new AtomicReference<>());
        assertEquals("error", v.verdict());
    }

    @Test
    void caseWithNothingToGradeIsAnErrorNotAPass() {
        AtomicReference<Prompt> seen = new AtomicReference<>();
        LlmJudge judge = new LlmJudge(ChatClient.create(fakeModel("{\"items\":[],\"summary\":\"ok\"}", seen)), "fake");
        JudgeVerdict v = judge.judge(new JudgeRequest(Map.of("id", "EMPTY-1",
                "checks", List.of(Map.of("type", "regex_absent", "pattern", "x"))), "reply", List.of()));
        assertEquals("error", v.verdict());
        assertEquals(null, seen.get(), "the model is not called");
    }

    @Test
    void stubJudgeNeverPasses() {
        JudgeVerdict v = new StubJudge().judge(new JudgeRequest(CASE, "anything", List.of()));
        assertEquals("not_judged", v.verdict());
        assertEquals(3, v.items().size());
    }
}
