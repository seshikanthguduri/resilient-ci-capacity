# The Capacity Contract: Why We Stopped Running Critical CI on Spot

## An architecture decision, the tradeoff we accepted, and a small model that shows the failure math

A while back I wrote about the week spot nodes kept eating our CI pipeline. Jobs died mid-run with node-not-available errors, retries piled up, and the failure pattern looked random until we traced it to Karpenter doing exactly what it was told to do: treating our CI nodes as cheap, replaceable capacity, because we had told it they were.

This piece is the decision that came out of that incident. Not the debugging story, the architecture call, and the tradeoff we accepted on purpose.

## The wrong mental model

We treated Spot as cheap capacity. It is not. Spot is a loan. The capacity is real, but the terms say it can be called back with short notice, and Karpenter's consolidation makes that worse in a specific way: it actively looks for underused nodes to terminate and replace. A CI runner mid-job looks, from the outside, a lot like a node that could be packed tighter.

Once you say it that way, the design question changes. It is not "how do we make Spot reliable?" You cannot. The question is "which jobs can afford to be interrupted, and which ones cannot?" Every job in a pipeline has a failure cost. A lint job that reruns in forty seconds has a low one. A forty-minute integration suite that gates a release, or a stateful job that corrupts its own workspace when killed, has a high one. We were running both on the same terms.

## The two options on the table

Option one: keep everything on Spot and get better at retrying. Smarter backoff, idempotent jobs, checkpointing where we could. This is the option that feels free, and it is the one we had effectively chosen by default. Its problem is structural. Retries hide the failure rate instead of reducing it, every retry burns the same cheap minutes again, and the longest jobs, the ones with the highest failure cost, are statistically the most likely to be interrupted because they hold the node the longest.

Option two: tier the capacity. Two node pools with two different promises. The Spot pool takes work that is short, stateless, and safe to rerun. The on-demand pool takes the critical tier, and placement is enforced by taints, tolerations, and runner tags, not by convention or documentation. A job lands on the on-demand pool because the scheduler contract says so, not because someone remembered a wiki page.

We picked option two.

## The contract, stated plainly

- Every CI job is classified by failure cost, not by team or by habit.
- Retry-safe jobs run on Spot and are expected to occasionally rerun. That is priced in.
- Critical jobs run on on-demand capacity that does not get consolidated out from under them.
- The on-demand pool has a hard size limit. That limit is the cost guardrail. If the critical tier grows, it grows by a decision, not by drift.
- Classification is reviewed when a job's failure starts hurting. Jobs get promoted to the critical tier based on evidence, not complaints.

## What the model says

I built a small simulation of the failure mechanism to check the intuition before trusting it, and the code is public with the full case study (link below). Two hundred jobs, twelve runner slots, Spot interruptions modeled at a mean of fifty minutes. Numbers from the default run:

- All Spot: 62 failed attempts, total run time 323.6 minutes.
- Tiered: 14 failed attempts, total run time 222.3 minutes.
- Relative capacity cost: 966.2 for all Spot, 2091.2 for tiered.

Read those honestly. Tiering cut failed attempts by about 77 percent and shortened the overall run by about a third, because retries are not free in time either. It also cost roughly twice as much in raw capacity terms. That is the tradeoff, and I would take it again, because the cost increase is bounded. Only the critical tier pays on-demand prices. The bulk of CI volume, the short retry-safe jobs, still runs on Spot. What we bought with the difference is that the failures stopped landing on the jobs where failure is expensive.

## What the model does not prove

It is a model of a mechanism, not production telemetry. It shows that if interruptions work the way Spot and consolidation actually work, then job length and interruption risk compound, and tiering breaks that compounding for the jobs that matter. Your interruption rate, job mix, and cloud bill will differ. The shape of the result is the part I trust.

## The rule I kept

Match the job's failure cost to the capacity's failure promise. Cheap capacity with an interruption clause is a fine home for work that shrugs off interruption. It is a bad home for work that cannot. Most mixed fleets do not need more reliability everywhere. They need the reliability pointed at the right tier, and a contract that keeps it there.

The full case study, the Karpenter node pool manifests, the Terraform sketch, and the simulator are here: https://github.com/seshikanthguduri/resilient-ci-capacity

The incident that started it: https://medium.com/@seshikanthguduri/when-spot-nodes-eat-your-ci-pipeline-1bfc53a7f79b
