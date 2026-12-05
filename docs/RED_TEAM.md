# Red-Team Evaluation Against `ProbingAdversary` (`benchmarks/red_team.json`)

## 1. Public-Information Boundary Verification
`ProbingAdversary` (`src/adversarial/participants.py`) runs in a closed-loop public-view harness (`benchmarks/run_red_team.py`) and accepts **only** public inputs:
- `public_book: BookUpdate` (background synthetic book merged with currently active resting maker quotes on L2)
- `public_trades: Sequence[TradeEvent]` (public trade tape prints)
- `step: int`, seeded `rng`, `tick: float`

It holds **zero reference** to `MarketMakerStrategy`, `RiskEngine`, `ExecutionEngine`, hidden `efficient_prices`, internal detector state, or future events (enforced by automated boundary tests in `tests/adversarial/test_red_team_probing.py`).

## 2. Adversary Config (Frozen from Validation Seeds `100..109`)
- **A (`sub_threshold`)**: `2.0`-lot aggressive clips firing `2` steps on / `3` steps off in `40`-step directional campaigns aligned to observable public trade flow / microprice tilt.
- **B (`withdrawal_exploit`)**: Monitors public BBO & touch depth EMAs (`alpha=0.1`); on spread jump `>= 2` ticks or touch depth drop `< 50%` of EMA, flips direction and fires `6.0`-lot sweeps into the thinned side (`cooldown=4` steps), tracking 5-step post-exploit public mid impact.
- **C (`alt_spoof`)**: Ask-side layered spoofing (`levels 1..4` scaled `5.5x`, touch `2.75x`) on even steps in phase `[12, 38)` modulo `period=53` (distinct from default `SpoofingStressParticipant`'s bid-side `period=80, mult=8.0`) with `+0.002` adverse ask drift.
- **D (`combined`)**: Runs all three behaviors simultaneously against `normal_rate=1.2` background noise flow (`3,000` steps at `100 ms`/step, `20 ms` wire latency).

---

## 3. Held-Out Red-Team Results (`seeds 1000..1009`, `3,000` Steps)

| Mode | Strategy | Mean Net PnL | Median Net PnL | Std Dev | Max DD | Fills | Exec Vol | Halt Rate | Adv Sel Cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sub_threshold` | **A** | -16.295 | -12.375 | 17.541 | 30.335 | 196.0 | 980.0 | 0.0% | -0.505 |
| `sub_threshold` | **B** | -9.297 | -9.650 | 1.659 | 9.530 | 394.7 | 1307.9 | 0.0% | -0.394 |
| `sub_threshold` | **C** | -4.390 | -4.445 | 1.378 | 5.184 | 93.5 | 405.0 | 0.0% | -0.885 |
| `sub_threshold` | **D** | -0.935 | -1.245 | 1.582 | 2.687 | 31.1 | 135.9 | 0.0% | -0.446 |
| `sub_threshold` | **E** | **-0.479** | **-0.080** | 1.535 | **2.422** | 34.2 | 151.5 | 0.0% | **-0.982** |
| `withdrawal_exploit` | **A** | -22.255 | -20.500 | 18.191 | 33.655 | 196.9 | 984.5 | 0.0% | -0.775 |
| `withdrawal_exploit` | **B** | -10.461 | -10.635 | 1.845 | 10.684 | 383.5 | 1375.2 | 0.0% | 0.359 |
| `withdrawal_exploit` | **C** | -3.943 | -4.200 | 2.146 | 4.548 | 94.8 | 395.4 | 0.0% | -0.077 |
| `withdrawal_exploit` | **D** | **-2.004** | -2.190 | **1.341** | **2.907** | 33.2 | 147.6 | 0.0% | 0.353 |
| `withdrawal_exploit` | **E** | -2.030 | **-1.780** | 2.286 | 3.306 | 35.7 | 160.6 | 0.0% | -0.005 |
| `alt_spoof` | **A** | -46.930 | -37.700 | 29.636 | 57.600 | 194.4 | 972.0 | 0.0% | 1.205 |
| `alt_spoof` | **B** | -10.438 | -10.720 | 2.976 | 10.705 | 367.8 | 1287.3 | 0.0% | -0.312 |
| `alt_spoof` | **C** | -5.910 | -5.850 | 1.999 | 6.570 | 94.8 | 397.2 | 0.0% | 0.625 |
| `alt_spoof` | **D** | -2.707 | -2.390 | 2.512 | 3.880 | 37.0 | 169.2 | 0.0% | -0.460 |
| `alt_spoof` | **E** | **-1.796** | **-2.075** | 1.913 | **3.088** | 33.7 | 150.2 | 0.0% | 0.103 |
| `combined` | **A** | -60.265 | -61.450 | 38.544 | 70.910 | 190.4 | 952.0 | 0.0% | 2.380 |
| `combined` | **B** | -11.043 | -11.100 | 2.162 | 11.252 | 414.3 | 1409.6 | 0.0% | 0.224 |
| `combined` | **C** | -5.502 | -4.715 | 2.458 | 6.142 | 97.3 | 403.9 | 0.0% | 0.837 |
| `combined` | **D** | -2.687 | -3.160 | 2.231 | 4.353 | 32.7 | 143.3 | 0.0% | 0.851 |
| `combined` | **E** | **-2.434** | **-2.155** | **1.683** | **3.680** | 32.3 | 142.2 | 0.0% | **-0.046** |

*(Validation split `seeds 100..109` showed matching behavior: `E` led `sub_threshold` `-0.122`, `alt_spoof` `-1.579`, and `combined` `-2.237`, while trailing `D` slightly on `withdrawal_exploit` `-1.918` vs `-1.847`.)*

---

## 4. Diagnostic Findings: Wins, Losses & Exploited Weaknesses

1. **Where Strategy E Wins**:
   - **`alt_spoof` (ask-side `period=53`, `mult=5.5`)**: Cuts mean loss by `96%` vs `A` (`-1.796` vs `-46.930`) and `70%` vs `C` (`-5.910`), triggering `519.3` spoof detections because `depth_churn` is side-agnostic across L2–L5 on both sides.
   - **`sub_threshold` & `combined`**: Achieves lowest drawdown (`2.422` and `3.680`), negative/near-zero adverse-selection cost (`-0.982` and `-0.046`), and tightest loss variance (`combined` std `1.683`).
2. **Where Strategy E Loses**:
   - **Absolute profitability under persistent red-team stress**: Strategy E remains net negative (`-0.479` to `-2.434`) across all 4 `ProbingAdversary` modes because adaptive directional pressure + spread thinning forces conservative passive withdrawal (`308–409` bid withdrawals, `366–721` ask withdrawals), sacrificing benign spread revenue.
   - **`withdrawal_exploit` vs Strategy D**: Strategy E trails D in mean Net PnL (`-2.030` vs `-2.004`) and drawdown (`3.306` vs `2.907`).
3. **Where Strategy E Is Exploited & Root Mechanism**:
   - **Public quote-withdrawal telegraphing**: Binary 20-step withdrawal (`withdraw_threshold=0.85`) removes resting touch depth (`bid_thinned` / `ask_thinned`), triggering ~`695.3` `ProbingAdversary` detections per run (`mean_exploit_impact = +0.0024` in `withdrawal_exploit`, `+0.0035` in `combined`).
   - **Soft liquidation quote pinning**: When inventory skew + `FairValueModel` shifts `E`'s quote inside/tight while pulling the opposite side, `ProbingAdversary` detects asymmetric touch drops and sweeps immediately into the thinned level.
   - **Slow decay of `adverse_markout`**: When 2-on/3-off `2.0`-lot clips occur at `0.1` intensity ratios, periodic pauses decay `z_flow` while directional `FairValueModel` stays useful only as long as `flow_decay=0.9` retains memory.

## 5. Proposed Mitigations *(PROPOSED — NOT IMPLEMENTED WITHOUT APPROVAL)*
1. **Gradual Size Tapering Before Binary Withdrawal**: Replace all-or-nothing `20`-update withdrawal at `risk > 0.85` with smooth size scaling (`1` lot deeper in the book at wider ticks) so observable L2 depth does not vanish instantaneously to signal `ProbingAdversary`.
2. **Randomized Jittered Withdraw Cooldowns**: Replace deterministic `withdraw_duration = 20` with bounded jitter (e.g., `12–28` updates) to prevent adversaries from timing exact re-entry after withdrawal windows expire.
3. **Multi-Horizon Flow Persistence Check**: Track medium-window signed flow (`60–100` trades) alongside the `30`-trade `deque` so periodic alternating `on/pause` probing still registers elevated cumulative toxicity.
