# Taste
- When the user asks to "review" a document or plan, they want the assistant's own assessment/opinion ("tell me what you think") presented first, rather than the assistant immediately rewriting or editing the file. Confidence: 0.7
- Prioritizes resource efficiency: cares about performance, CPU/memory usage, and overall footprint, and repeatedly asks for further optimization/refactor rounds rather than settling after one pass. Confidence: 0.6
- Prefers complete, production-ready implementations over scaffolds or placeholders: when asking for features, wants them fully built out, hardened, and verified rather than stubbed. Confidence: 0.6
- Expects implementation changes to be verified with checks (tests, typecheck, build) before being reported as done. Confidence: 0.7
- Prefers listed improvements to be worked through one at a time ("go one by one"), with each item completed and verified before moving to the next, rather than batched together. Confidence: 0.55
- Expects the assistant to commit finished, verified work itself instead of leaving changes sitting uncommitted in the working tree. Confidence: 0.55
- When the assistant ends with a "which do you want next?" question, the user prefers it to make the call itself and proceed with what it judges best, rather than asking them to choose. Confidence: 0.55
