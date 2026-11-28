# Code standards

1. **No model in the gateway.** `sre_stl/gateway/` and `sre_stl/stl/` are plain code. The gateway builds its own snapshot for every judgement and never takes the agent's account of the system as input (premise P7).
2. **Core never imports packs.** Everything about TradePass lives in `packs/tradepass/`. Core's tests run against `packs/_dummy/` as well.
3. **Fail closed.** A signal that can't be read is absent, never zero or a guess. A guard with an absent signal is "unavailable" and refuses; a premise with an absent diagnostic applies its declared response.
4. **Nothing twice.** Every gateway decision has an idempotency key `incident:step:action_hash`; a repeated call returns the recorded decision.
5. **Shadow is enforced in code.** `Gateway(actuation=True)` raises. Turning actuation on is a later phase with its own plan.
6. **Contract before code.** A change to `contract.yaml` or `PREMISE_CARDS.md` passes `uv run sre-stl lint packs/tradepass`, and the cards are written before the runs they govern.
7. **Read-only on the target.** Anything that touches `tradepass-xprize` is in `sre_stl/signals/sources.py` and only reads.
8. **Tests.** Every guard and premise has a test on each side of its threshold. Durable behaviour is tested against a real Postgres (`SRE_TEST_PG`).
9. **Plain names, short modules, no speculative abstraction.**
