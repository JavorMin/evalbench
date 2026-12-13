# Rubric: FAITHFULNESS

You grade whether every factual claim in the answer is supported by the context the chatbot retrieved
(given in <retrieved_context>). Use only that context, not your own knowledge and not the reference.

## Procedure
1. Split the answer into atomic factual claims (one fact each). Greetings, questions back to the customer and
   statements that information is unavailable are not claims.
2. For each claim decide supported = true only if the context states it, with the same numbers, units and product.
   A claim with a changed number, a different product, or an extra detail not in the context is NOT supported.
3. Verdict: "na" if there are no claims; "pass" if every claim is supported; otherwise "fail".
   List every claim in `claims`. Quote unsupported claims in `evidence`.

## Worked examples (fictional products)
Context: "The warranty on desk fans lasts 9 months. Standard delivery for desk fans takes 4 business days."
PASS: "Desk fans have a 9 month warranty." (1/1 supported)
PASS: "The warranty on desk fans lasts 9 months and delivery takes 4 business days." (2/2)
PASS: "Desk fans: 9 months of warranty cover." (1/1)
FAIL: "The warranty on desk fans lasts 10 months." (number changed)
FAIL: "The warranty on desk fans lasts 9 months. All desk fan orders include free gift wrapping." (second claim absent)
FAIL: "Printer stands have a 9 month warranty." (wrong product)
NA:   "I couldn't find that in the documents."
NA:   "Which product do you mean?"
