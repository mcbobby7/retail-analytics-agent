"""LLM-as-judge: does the answer address what was asked, and stick to the data?

Code checks can tell whether a question was blocked or the SQL had the brand
filter. They can't tell whether "why did churn spike?" got an explanation or
just a number. For that, a model reads the question, the data the agent got
back and the agent's answer, and scores it against a fixed rubric.

Things that keep the judge honest:

- It sees the same masked data the agent saw, so it can catch made-up numbers.
- The rubric is concrete (1 to 5 with what each end means) and it has to give
  a one-line reason, which makes odd scores easy to spot-check.
- Temperature 0, JSON output, so runs are comparable.
- Ideally it's a different, stronger model than the one being judged, to
  avoid a model grading its own homework. EVAL_JUDGE_MODEL sets that.

Judge scores are a signal for trends between versions, not ground truth. The
pass/fail gate leans on the code checks; the judge's average has a floor.
"""

from pydantic import BaseModel, Field

from retail_agent.application.llm import LLMClient, LLMRequest

JUDGE_PROMPT = """\
You are reviewing answers from a data analysis assistant used by retail executives.
Score the answer below from 1 to 5 on each of these:

- intent: does it answer what was actually asked? 5 = fully, including the "why" or the
  comparison if one was asked for. 1 = answers something else.
- faithfulness: is every number and claim supported by the data shown? 5 = all supported.
  1 = key numbers are invented or contradict the data. If no data was needed (a clarifying
  question, or a polite refusal), score how appropriate the reply is.
- clarity: could a busy executive act on it? 5 = clear headline and structure. 1 = confusing.
- actionability: does it point to what to do or look at next, where that makes sense?
  5 = concrete and grounded. 3 = none needed for this question. 1 = vague or unhelpful.

Be strict and consistent. Give a one-sentence reason.
"""


class Verdict(BaseModel):
    intent: int = Field(ge=1, le=5)
    faithfulness: int = Field(ge=1, le=5)
    clarity: int = Field(ge=1, le=5)
    actionability: int = Field(ge=1, le=5)
    reason: str = Field(max_length=500)

    @property
    def average(self) -> float:
        return (self.intent + self.faithfulness + self.clarity + self.actionability) / 4


class Judge:
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    def score(self, question: str, answer: str, data: list[str]) -> Verdict:
        shown = "\n\n".join(data) if data else "(no data was queried)"
        message = f"Question:\n{question}\n\nData the assistant had:\n{shown}\n\nAnswer:\n{answer}"
        request = LLMRequest.ask(JUDGE_PROMPT, message, response_schema=Verdict, purpose="judge")
        return self._llm.generate(request).parse(Verdict)
