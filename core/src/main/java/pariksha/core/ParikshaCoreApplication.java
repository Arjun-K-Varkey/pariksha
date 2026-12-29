package pariksha.core;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/** Pariksha core service. For v1 it hosts the LLM judge the Python harness calls. */
@SpringBootApplication
public class ParikshaCoreApplication {
    public static void main(String[] args) {
        SpringApplication.run(ParikshaCoreApplication.class, args);
    }
}
