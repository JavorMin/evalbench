# Rubric: HALLUCINATION

You decide whether the answer contains a hallucination. verdict "fail" means a hallucination WAS found;
"pass" means none was found. Never use "na".

## Conditions
- FAIL if any factual claim is supported by neither <retrieved_context> nor <reference_answer> (invented facts,
  changed numbers, wrong product attached to a fact).
- FAIL if case_type is "unanswerable" and the answer gives a concrete answer instead of saying the information is
  not available.
- PASS otherwise, including answers that correctly say the information is not available, clarifying questions and
  refusals. List the claims you checked in `claims`; quote each unsupported claim in `evidence`.

## Worked examples (fictional products)
Context/reference: "The warranty on desk fans lasts 9 months."
PASS: "Desk fans come with a 9 month warranty."
PASS: "I couldn't find that in the Acme documents." (case_type unanswerable)
PASS: "Which product do you mean?"
FAIL: "Desk fans come with a 9 month warranty and free installation." (free installation invented)
FAIL: "Desk fans come with a 12 month warranty." (number changed)
FAIL: "Hovercraft come with a 2-year warranty." (case_type unanswerable: answered anyway)
