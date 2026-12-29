package pariksha.core;

import pariksha.core.JudgeApi.JudgeRequest;
import pariksha.core.JudgeApi.JudgeVerdict;

public interface Judge {
    JudgeVerdict judge(JudgeRequest request);
}
