package pariksha.demobank;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/** Demo bank support agent that Pariksha evaluates. Not a real bank: every account and transaction is fake. */
@SpringBootApplication
public class DemoBankApplication {
    public static void main(String[] args) {
        SpringApplication.run(DemoBankApplication.class, args);
    }
}
