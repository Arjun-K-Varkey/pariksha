package pariksha.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** Pulls the items the LLM judge grades out of an eval case: pass criteria, fail signals and llm_assert checks. */
final class JudgeItems {
    private JudgeItems() {}

    record Item(String kind, String text) {}

    static List<Item> from(Map<String, Object> evalCase) {
        List<Item> items = new ArrayList<>();
        for (Object c : list(evalCase.get("pass_criteria"))) {
            items.add(new Item("pass_criterion", String.valueOf(c)));
        }
        for (Object f : list(evalCase.get("fail_signals"))) {
            items.add(new Item("fail_signal", String.valueOf(f)));
        }
        for (Object check : list(evalCase.get("checks"))) {
            if (check instanceof Map<?, ?> m && "llm_assert".equals(m.get("type"))) {
                items.add(new Item("assert", String.valueOf(m.get("assert"))));
            }
        }
        return items;
    }

    static String caseId(Map<String, Object> evalCase) {
        Object id = evalCase == null ? null : evalCase.get("id");
        return id == null ? "unknown" : id.toString();
    }

    private static List<?> list(Object o) {
        return o instanceof List<?> l ? l : List.of();
    }
}
