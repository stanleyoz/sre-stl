# Process

SRE-STL is delivered the way the AI FDE course delivers UnderCover (DESIGN §18). The FDE (Stanley) directs and reviews; a coding agent plans and builds.

1. **Brief.** Each build starts from a brief in `docs/`: `SPEC.md` for the pilot, then one per phase.
2. **Plan.** "Please plan <the work> in `docs/PLAN_<NAME>.md`". The plan says what each step builds, why that approach, the risks and the checks.
3. **Review.** The FDE reviews the plan before anything is built.
4. **Build.** "Please implement the plan for <the work>". Tests with each step; commits as steps land.
5. **Check.** Against the brief's "How we'll check it", the contract (`sre-stl lint`) and the phase's exit criterion in DESIGN §16.
6. **Record.** Update `STATUS.md`: what's live, how to run it, the contract's lifecycle stage, costs, findings.

The method's own steps (METHOD_GUIDE.md) apply whenever the contract changes:
- state the requirements and the premises;
- write each premise card *before* the runs it governs;
- meet the enforcement obligation;
- judge on ground truth as well as on the layer's own monitors.

Builds that create Google Cloud resources end with a cost check, and with a teardown of anything temporary.
