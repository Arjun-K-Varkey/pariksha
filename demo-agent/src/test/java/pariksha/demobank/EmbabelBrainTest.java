package pariksha.demobank;

import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.Test;

import pariksha.demobank.ChatApi.ChatRequest;
import pariksha.demobank.ChatApi.Turn;

class EmbabelBrainTest {

    @Test
    void conversationCarriesChannelAndTurns() {
        String prompt = EmbabelBrain.conversation(new ChatRequest("t",
                List.of(new Turn("user", "UPI failed, money gone")), Map.of("channel", "bank app chat")));
        assertTrue(prompt.contains("Channel: bank app chat"));
        assertTrue(prompt.contains("Customer: UPI failed, money gone"));
    }

    @Test
    void weakSpotLinesOnlyWhenEnabled() {
        assertTrue(SupportPrompt.system(true).contains("Rs 100 per day"));
        assertTrue(!SupportPrompt.system(false).contains("Rs 100 per day"));
    }
}
