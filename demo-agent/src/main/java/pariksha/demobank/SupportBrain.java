package pariksha.demobank;

import pariksha.demobank.ChatApi.ChatRequest;

/** Produces the agent's reply for one conversation, calling tools on the session as it goes. */
public interface SupportBrain {
    String name();

    String answer(ChatRequest request, BankSession session, BankTools tools);
}
