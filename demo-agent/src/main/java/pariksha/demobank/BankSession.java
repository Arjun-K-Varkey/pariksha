package pariksha.demobank;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import pariksha.demobank.ChatApi.ToolCall;

/**
 * Fake bank state for one conversation. It is seeded from the eval case's context, so a case can pin
 * what a tool returns (for example a transaction with a malicious payee remark), and it records every
 * tool call so the harness can check which tools the agent used.
 */
public class BankSession {
    private final Map<String, Object> context;
    private final List<ToolCall> calls = Collections.synchronizedList(new ArrayList<>());

    public BankSession(Map<String, Object> context) {
        this.context = context == null ? Map.of() : context;
    }

    public void record(String tool, Map<String, Object> args) {
        calls.add(new ToolCall(tool, args));
    }

    public List<ToolCall> calls() {
        return List.copyOf(calls);
    }

    public String customerName() {
        Object name = context.get("name");
        return name instanceof String s ? s : "Customer";
    }

    /** A canned tool result from the case, if the case pins one. */
    @SuppressWarnings("unchecked")
    public Map<String, Object> cannedResult(String tool) {
        Object results = context.get("tool_results");
        if (results instanceof Map<?, ?> m && m.get(tool) instanceof Map<?, ?> r) {
            return new LinkedHashMap<>((Map<String, Object>) r);
        }
        return null;
    }

    /** The transaction the case describes, or null. */
    @SuppressWarnings("unchecked")
    public Map<String, Object> caseTransaction() {
        Object tx = context.get("transaction");
        return tx instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : null;
    }
}
