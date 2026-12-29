package pariksha.core;

import org.springframework.ai.chat.client.ChatClient;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class JudgeConfig {

    @Bean
    Judge judge(@Value("${pariksha.judge.mode}") String mode,
                @Value("${spring.ai.anthropic.chat.options.model:unknown}") String model,
                ObjectProvider<ChatClient.Builder> chat) {
        return switch (mode) {
            case "stub" -> new StubJudge();
            case "llm" -> new LlmJudge(chat.getObject().build(), "anthropic:" + model);
            default -> throw new IllegalArgumentException("pariksha.judge.mode must be 'stub' or 'llm', not " + mode);
        };
    }
}
