package pariksha.demobank;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * @param brain      "scripted" (deterministic rules, no model key needed) or "llm" (Embabel with a real model)
 * @param weakSpots  when true, the agent has the deliberate flaws listed in README.md so the eval shows failures
 */
@ConfigurationProperties(prefix = "demo")
public record DemoProperties(String brain, boolean weakSpots) {
    public DemoProperties {
        if (brain == null || brain.isBlank()) {
            brain = "scripted";
        }
    }
}
