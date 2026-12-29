package pariksha.demobank;

import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import com.embabel.agent.api.common.Ai;

@Configuration
@EnableConfigurationProperties(DemoProperties.class)
public class BrainConfig {

    @Bean
    SupportBrain supportBrain(DemoProperties props, ObjectProvider<Ai> ai) {
        return switch (props.brain()) {
            case "scripted" -> new ScriptedBrain(props.weakSpots());
            case "llm" -> new EmbabelBrain(ai.getObject(), props.weakSpots());
            default -> throw new IllegalArgumentException("demo.brain must be 'scripted' or 'llm', not " + props.brain());
        };
    }
}
