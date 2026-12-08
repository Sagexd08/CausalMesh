# Product requirements: Causalmesh accountable agent execution

**Document type:** vision PRD / product definition · **Status:** proposed product direction; not an implementation-status statement · **Date:** 2026-12-08 · **Audience:** product, engineering, design partners, and research collaborators

Related: [market context and vision](../MARKET-CONTEXT.md) · [ICP profiles](ICP.md) · [current implementation claims](claims-ledger.md)

## 1. Executive summary

Causalmesh is intended to become the **accountability infrastructure for autonomous work**. It connects task authority, agent identity, runtime policy, shared-work coordination, and independently verifiable evidence across agent frameworks and the systems they affect.

An operator should be able to answer, for a consequential action: **Who or what initiated this task? Which agent acted under what delegated authority? What policy decision was made before execution? What happened to the resource? Can another party verify the record?**

The product is not a model safety layer or another general-purpose orchestration framework. It is a control and evidence layer around execution, designed to complement identity providers, agent runtimes, observability stacks, and sandboxing. The software-development workflow is the proposed first market because tools, shared resources, and collaboration outcomes can be made concrete. The architecture may later extend to other agents that act through tools and APIs.

This is a strategic PRD for what Causalmesh could be. Its capabilities and success measures below are proposals, not claims about what the current repository delivers.

## 2. Vision and product thesis

### Vision

**People can delegate meaningful work to agents without delegating blind trust.**

### Mission

Make agent authority explicit before action, coordination inspectable while work happens, and evidence independently verifiable after the fact.

### Product thesis

As agents gain autonomy, the unit of trust should move from “this agent is trusted” to **“this action was authorized for this task, by this principal, under these constraints, and the outcome is evidenced.”**

For each consequential action, Causalmesh aims to connect:

`principal → mandate → agent/delegation → policy decision → action → observed effect → verifiable evidence`

The model needs to be portable across agent frameworks while retaining integration with existing identity, policy, telemetry, and containment systems. It must keep policy decisioning outside model reasoning and be explicit about where enforcement does and does not apply.

## 3. Problem statement

Agent stacks commonly have separate answers to separate questions:

- Identity systems authenticate people, workloads, or API clients, but do not always carry task-specific authority through a chain of subagents.
- Orchestration systems manage state, steps, retries, and human review, but are not necessarily the enforcement authority for each external side effect.
- Telemetry and tracing systems help explain execution, but an execution trace alone does not establish that actions were authorized or that the record is complete and tamper-evident.
- Runtime policy products can allow or block calls, but may be specific to one platform, protocol, or policy store.
- Sandboxes restrict what code can reach, but do not inherently bind an action to a task mandate or produce portable evidence about why it was allowed.
- Multi-agent coding workflows can share files or messages without proving that declared ownership, dependencies, or commitments were respected.

Teams either assemble these controls themselves or accept gaps between authority, execution, coordination, and evidence. The proposed product makes those relationships first-class and interoperable.

## 4. Target customers and jobs

### Primary customer: agent-platform and AI developer-tool builders

Agent runtime, coding-agent, and developer-tool vendors building for professional teams. They want to offer customers a credible authority, policy, and evidence story across tools and frameworks without building every control from scratch.

**Job to be done:** “When my agent product takes actions for a customer, help me show that the action came from a valid task mandate, passed the customer's rules, and produced evidence their team can inspect.”

### Secondary customer: enterprise AI platform and security teams

Organizations operating agents across several runtimes, frameworks, cloud platforms, or developer environments. They want consistent action controls and investigation evidence while retaining existing IAM, SIEM, orchestration, and sandbox investments.

**Job to be done:** “When we allow agents to act across internal systems, give us a consistent way to define authority, enforce constraints, attribute actions, and investigate outcomes.”

### Community and research users

Agent researchers and benchmark teams who need repeatable experiments and measures of coordination, policy adherence, cost, and task outcome. They inform the product and validate product claims; they are not assumed to be the first commercial buyer.

Detailed account hypotheses, champions, triggers, disqualifiers, and discovery questions are in [ICP.md](ICP.md).

## 5. Product principles

1. **Authority before action.** The control plane makes decisions; the model does not authorize itself.
2. **Task-scoped delegation.** Agents and subagents receive only the authority needed for the assigned task, with delegation unable to expand parent authority.
3. **Deterministic enforcement.** Probabilistic signals may inform risk tiers or human review, but a model's policy opinion is not the enforcement decision.
4. **Evidence includes outcomes and refusals.** Record attempts, decisions, effects, errors, and missing evidence rather than logging only successful actions.
5. **Interoperate instead of replace.** Integrate with existing identity, policy, runtime, sandbox, telemetry, and audit tools.
6. **State coverage honestly.** Expose which actions are mediated, which can bypass controls, and where evidence is incomplete.
7. **Minimize sensitive collection.** Store decision-relevant facts and hashes by default; collect prompts, arguments, or content only when configured and justified.
8. **Human attention is a scarce resource.** Escalate by risk and context, and measure approval burden and unnecessary blocks.
9. **Measure task quality and coordination separately.** Success, dependency resolution, policy adherence, rework, latency, and cost are not substitutes for one another.

## 6. Product experience and core workflow

### Administrator setup

1. Connect an identity source and select an agent runtime or tool boundary.
2. Define a policy using resources, operations, risk levels, budgets, approval rules, and time limits.
3. Preview policy outcomes against representative agent actions and existing telemetry.
4. Start in observe/shadow mode, then enable enforce mode for a selected workflow.
5. Review coverage: which action types are mediated, which are not, and why.

### Agent execution

1. A trusted principal creates or approves a task mandate with scope and expiration.
2. An agent receives a scoped identity and tools; any child agent receives narrower authority.
3. Before a consequential tool call, the enforcement point sends an action request to the policy decision service (or local engine).
4. The policy returns allow, deny, or approval-required, with a reason and policy version.
5. Allowed actions execute; the result or error is captured and linked to the request and decision.
6. Evidence is committed to an append-only, integrity-protected record. High-risk workflows may anchor or export records to a separate trust domain.

### Investigation and audit

1. An operator searches by task, initiating principal, agent, resource, decision, or time range.
2. The operator sees the mandate, delegation chain, policy version, decision reason, action metadata, result, and evidence gaps.
3. The operator exports a portable evidence package.
4. An independent verifier checks signatures, sequence integrity, policy references, anchoring, and artifact digests without requiring a live agent runtime.

## 7. Functional requirements

Priorities: **P0** required for the first coherent product; **P1** next expansion; **P2** strategic horizon. Requirements describe intended behavior, not repository implementation.

### A. Identity, mandate, and delegation

- **P0:** The system MUST distinguish the initiating principal, agent identity, runtime instance, and task/run identity.
- **P0:** A mandate MUST represent task purpose, permitted resources and operations, constraints, budget/risk limits where configured, expiry, and authorizing principal.
- **P0:** Each action decision MUST link to the applicable mandate, identity, and policy version.
- **P1:** Delegated authority MUST attenuate: a child agent or downstream tool cannot receive more authority than its parent mandate permits.
- **P1:** Administrators MUST be able to revoke or expire authority during execution and establish policy for in-flight actions.
- **P2:** Identity and evidence MUST support cross-organization verification without requiring each relying party to trust the agent host's private database.

### B. Policy decision and action enforcement

- **P0:** A policy engine MUST evaluate an action before the protected operation is invoked at supported integration points.
- **P0:** The decision model MUST include allow, deny, and approval-required outcomes, with a stable decision identifier and human-readable reason.
- **P0:** Policies MUST support principal/agent, task mandate, resource, operation, context, time, and configured budget constraints.
- **P0:** The product MUST provide a clear configuration for enforcement behavior when the decision service is unavailable, with safe defaults for the declared risk class.
- **P0:** The product MUST expose a coverage inventory and identify bypass paths; it MUST NOT imply that unintegrated execution is controlled.
- **P1:** Administrators MUST simulate policy changes against historical or synthetic actions before enforcing them.
- **P1:** High-risk rules MUST support separation of duties, time-bounded grants, just-in-time authorization, and revocation.
- **P2:** Policy APIs and bundles SHOULD support interoperable policy formats or adapters where this does not weaken deterministic evaluation.

### C. Approval and intervention

- **P0:** A high-risk action configured for review MUST pause before execution and present the reviewer with principal, agent, task mandate, requested action, target, relevant evidence, and policy reason.
- **P0:** Approval, denial, expiry, and cancellation MUST become part of the evidence record.
- **P1:** Reviewers MUST be able to approve a single action or a narrow, expiring scope; blanket approvals MUST be explicit and inspectable.
- **P1:** Operators MUST be able to pause a run or revoke future actions without corrupting completed evidence.
- **P2:** The system SHOULD support risk-adaptive review policies and measure approval rate, response time, override rate, and approval fatigue signals.

### D. Shared-work coordination

- **P0:** A multi-agent task MUST be able to declare shared resources, ownership, dependencies, and contested operations.
- **P0:** When a configured exclusive resource claim is active, mediated conflicting actions MUST be denied or routed through the configured resolution path.
- **P1:** The system SHOULD record proposed commitments, handoffs, dependency acknowledgements, and completion evidence so teams can compare commitments with actual outcomes.
- **P1:** Coordination reporting MUST distinguish communication volume, dependency resolution, resource contention, conflict, rework, task quality, elapsed time, and cost.
- **P2:** Agents SHOULD be able to discover relevant peer state through structured events without making unrestricted transcript sharing the only coordination mechanism.
- **P2:** Coordination policies SHOULD support resource classes beyond files, such as branches, tickets, deployment environments, and API objects.

### E. Verifiable evidence

- **P0:** The evidence model MUST capture task/run identity, principal/agent identity references, mandate reference, action request, policy version, decision and reason, execution result, timestamp or logical order, and integrity metadata.
- **P0:** Both allowed and refused attempts MUST be representable; absence of a record MUST NOT be presented as proof that no attempt occurred.
- **P0:** A verifier MUST check the evidence package independently of the live agent runtime and report exactly what was and was not validated.
- **P0:** For a signed task mandate, the verifier MUST recompute whether each recorded SDK tool action was within the mandate's tool, path, and expiry scope; an out-of-scope attempt is valid evidence only when the record shows it was denied.
- **P0:** Verification MUST make trust assumptions explicit, including key authority, event completeness, and anchoring. A valid signature MUST NOT be described as proof that the event is truthful.
- **P1:** Evidence SHOULD support external anchoring, key rotation, retention policies, export, and verification after the agent or issuer is offline.
- **P1:** The system SHOULD produce an investigation-ready evidence package with a chain-of-custody summary and explicit gaps.
- **P2:** Evidence SHOULD support selective disclosure and privacy-preserving attestations for cross-organization sharing.

### F. Integrations and interoperability

- **P0:** Provide a small SDK and at least one hosted or local enforcement gateway for tool actions.
- **P0:** The first product path MUST integrate with one high-value coding-agent workflow end to end, including the tools that can modify the repository.
- **P1:** Integrate with common protocols and runtimes such as MCP, OpenAI-compatible tool calling, and leading coding-agent frameworks based on design-partner demand.
- **P1:** Export trace context using OpenTelemetry conventions and decision/evidence events to common logging/SIEM destinations.
- **P1:** Integrate with existing identity systems rather than creating a parallel human identity directory.
- **P2:** Support multiple deployment models (local, customer VPC/self-hosted, and managed service) with consistent policy and evidence semantics.

### G. Operations and administration

- **P0:** Provide policy, identity, integration, and evidence coverage status for a chosen deployment.
- **P0:** Protect policy changes and signing keys with role-based administration and audit records.
- **P1:** Provide organization-wide policy versioning, rollout controls, break-glass procedures, and change review.
- **P1:** Support retention, redaction, export, and deletion controls appropriate to deployment and legal requirements.
- **P2:** Provide fleet-level risk and coordination analytics across agents and teams, with a clear path from aggregate signal to underlying evidence.

## 8. Non-goals and explicit boundaries

- Replacing LLMs, coding agents, orchestration frameworks, identity providers, SIEMs, or tracing systems.
- Proving that an agent's reasoning, statements, or output are truthful or correct.
- Preventing every prompt injection, exploit, or harmful action. A mediated policy decision does not replace sandboxing, least-privilege credentials, network egress controls, or secure application design.
- Claiming control over tools or side effects that bypass an integrated enforcement point.
- Treating a signed chain as complete evidence without addressing independent anchoring and trusted identity/key binding.
- Building a general-purpose agent marketplace or model provider.
- Claiming regulatory compliance or certification before a specific deployment has been assessed and validated.

## 9. Non-functional requirements

- **Security:** threat model policy bypass, confused deputy, prompt injection, replay, key compromise, privilege escalation, log tampering, and denial-of-service against the enforcement point.
- **Reliability:** preserve action outcomes and evidence across process crashes and network failures; define idempotency and recovery semantics for side-effecting calls.
- **Performance:** policy evaluation must add negligible latency in local mode and have a published p95 budget in gateway mode. Initial numerical thresholds are to be set with design partners and measured before commitment.
- **Privacy:** default to data minimization, redact secrets, separate evidence metadata from optional content capture, and document retention by deployment.
- **Portability:** avoid making core evidence semantics depend on one agent vendor or cloud provider; support open export formats and stable identifiers.
- **Auditability:** every policy decision can be replayed against the referenced policy and input facts where lawful and available; every verifier result states its trust boundary.
- **Accessibility and operations:** admin and approval flows must be usable under keyboard and screen-reader navigation, with practical alert volume and clear failure states.

## 10. Success measures

These are candidate product metrics; baselines and targets must be set through design-partner work.

### Customer value

- Time from integration start to first enforced, evidenced workflow.
- Reduction in bespoke policy/evidence integration work per supported runtime.
- Time to answer “who authorized this action, why was it allowed, and what changed?” during a drill or incident.
- Number of production workflows where the customer can demonstrate end-to-end mediation coverage.
- Design-partner conversion, continued use, and willingness to pay for the product's cross-platform evidence value.

### Control quality

- Fraction of declared consequential action types that are mediated; separately count known bypass paths.
- Correct allow/deny/approval outcome on a curated policy evaluation set.
- False-refusal rate and time lost to avoidable escalation.
- Policy decision latency, availability, and fail-open/fail-closed outcomes by policy class.
- Delegation chains with complete principal, agent, and mandate linkage.

### Evidence quality

- Fraction of mediated actions with a linked decision, outcome, policy version, and stable identity references.
- Tamper, deletion, reordering, replay, and truncation detection rates under declared anchoring assumptions.
- Independent verifier success on exported evidence packages without access to the live runtime.
- Investigation time and evidence gaps found during incident simulations.

### Coordination quality

- Task-level quality and completion reported separately from coordination measures.
- Dependency resolution, conflicting writes, rework, handoff delay, and time-to-merge.
- Cost and elapsed time per successful task as agent count and information/enforcement policy vary.

## 11. Proposed product sequence

### Stage 0 — Validate the wedge

Interview agent-platform builders and enterprise AI platform/security teams. Choose one coding-agent workflow with consequential actions. Record the current integration, control, evidence, and investigation process. Test whether portable evidence or coordination controls are a must-solve problem and identify the budget owner.

**Exit evidence:** named design partners, a real workflow, a buyer/user map, an agreed pilot outcome, and an explicit reason built-in controls are insufficient.

### Stage 1 — Accountable coding-agent execution

Deliver one end-to-end path: mandate and agent identity references; deterministic policy decisions at integrated tool boundaries; approval for selected high-risk actions; structured evidence for allow/deny/result; an offline verifier and export; transparent action coverage; one practical framework/runtime integration.

**Exit evidence:** design partners can install, define a policy, exercise an allowed and denied action, review a human approval, export evidence, and verify the resulting package. Measure latency, integration time, policy errors, and bypasses.

### Stage 2 — Multi-agent coordination and organization operations

Add attenuated delegation, shared-resource coordination, policy simulation/rollout, evidence anchoring/key lifecycle, telemetry/SIEM export, multiple runtimes, and organization-level operations. Validate coordination gains with real agent runs and controlled baselines.

**Exit evidence:** improved measured coordination or audit/investigation outcome without unacceptable false denials, latency, or operator burden.

### Stage 3 — Portable authority and trust across domains

Explore portable mandates, cross-organization verification, selective disclosure, dynamic revocation, broader non-coding agent support, and standards participation. Do this only after one repeatable customer workflow is established.

**Exit evidence:** external relying parties can validate a bounded authority/evidence package under explicit trust policies, with customer demand and privacy/security review.

## 12. Business model hypotheses

- **Open-source developer core:** SDK, local policy engine, verifier, export format, and community integrations reduce adoption friction and build trust.
- **Paid platform/control plane:** organization policy management, delegated identity workflows, evidence retention/anchoring, review and incident workflows, fleet analytics, and enterprise integration/support.
- **Embedded/OEM:** agent platform vendors pay to incorporate policy/evidence capabilities or use a commercial service for enterprise customers.

These are options to test, not a selected pricing model. The research does not establish that customers will pay for a standalone layer. Validate value against existing cloud/platform bundles and custom middleware before choosing packaging.

## 13. Risks and open questions

| Risk or question | Why it matters | Validation path |
|---|---|---|
| Platform bundling | Cloud and coding-agent vendors are adding policy, session logs, audit, and runtime controls. | Ask prospects what is already sufficient and which cross-platform gap remains. |
| Integration coverage | A policy decision only protects mediated operations. | Inventory bypass paths in real workflows and establish a coverage contract. |
| Evidence trust | Signatures do not prove truthful or complete records by themselves. | Threat-model key authority, independent log custody, anchoring, and verifier trust. |
| Existing IAM overlap | A new agent identity stack may be rejected. | Reuse workload identity and bind delegated mandate context; test with IAM owners. |
| Observability overlap | Traces already capture calls and outcomes. | Demonstrate the added value of pre-action policy decisions, mandates, and portable verification. |
| False denials and approval fatigue | Excessive controls can reduce autonomy and create unsafe workarounds. | Measure false-refusal and review burden in shadow and enforced pilots. |
| Privacy and data residency | Full prompts and arguments may contain sensitive data. | Minimize capture and validate redaction, retention, and deployment expectations. |
| Multi-agent benefits are task-dependent | More agents or more communication can increase cost and failures. | Benchmark multiple tasks/models and report costs and failure types, not only pass rates. |
| Buyer and budget are unproven | Need does not imply procurement or willingness to pay. | Interview budget owners; request paid pilot criteria and alternatives. |
| Standards churn | Emerging agent identity/evidence proposals may change. | Keep schemas versioned and adapters modular; claim compatibility only after testing. |

## 14. Research basis and limits

### Market and standards signals

- NIST NCCoE's 2026 concept work and stakeholder summary discuss applying identity, authorization, delegation, auditing, and non-repudiation to agents, including software-development and multi-agent use cases. This is project direction and stakeholder feedback, not a standard or mandate. [NIST concept paper](https://csrc.nist.gov/pubs/other/2026/02/05/accelerating-the-adoption-of-software-and-ai-agent/ipd) · [NIST stakeholder summary](https://pages.nist.gov/nccoe-ai-identity/summary-of-comments.html)
- NIST's 2026 design tenets propose distinct identities, linked delegation, least privilege, runtime authorization, human triggers, task mandates, policy/reasoning separation, deterministic decisions, monitoring, and immutable evidence. These inform requirements; they do not imply Causalmesh satisfies them. [NIST design tenets](https://www.nist.gov/blogs/cybersecurity-insights/design-tenets-agent-identity-management-systems)
- The NIST stakeholder comment summary shows continued debate about agent identity composition, delegation, and evidence. [NIST comment summary](https://pages.nist.gov/nccoe-ai-identity/summary-of-comments.html)
- The IETF Agent Audit Trail and post-hoc accountability documents are Internet-Drafts, useful as interoperability signals but not adopted requirements. [Agent Audit Trail draft](https://datatracker.ietf.org/doc/html/draft-sharif-agent-audit-trail-10) · [Post-hoc accountability draft](https://datatracker.ietf.org/doc/html/draft-sato-agent-accountability-refarch-02)

### Research papers and evaluations

- CooperBench identifies communication, commitment, and expectation failures in collaborative coding-agent tasks. Its benchmark result is not a general production estimate. [Paper](https://arxiv.org/abs/2601.13295)
- AsynCodeBench evaluates dependency-aware collaboration and illustrates why task-level pass/fail may miss unresolved cross-agent dependencies. Its task set is limited in size and scope. [Paper](https://arxiv.org/abs/2609.32662)
- “When Agents Coordinate” reports that shared files can reduce communication tokens for some high-agent-count, message-heavy tasks while adding overhead where the shared artifacts already carry coordination. The effect depends on task structure. [Paper](https://arxiv.org/abs/2608.16801)
- “Towards a Science of Scaling Agent Systems” reports large variation by task and architecture in a broad benchmark study. This supports task-specific evaluation, not a claim about coding-agent ROI. [Paper](https://arxiv.org/abs/2512.08296)
- OWASP's agent security guidance treats authorization middleware as one control among least privilege, credential, network, and sandbox controls. [OWASP AI Agent Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html)

### Competitive and adjacent product signals

- Microsoft Agent Governance Toolkit describes policy enforcement for agent tool execution, including MCP-focused integration. [Project](https://github.com/microsoft/agent-governance-toolkit)
- Datadog AI Guard evaluates agent prompts and tool calls against policy and exports findings into security/observability workflows. [Product](https://docs.datadoghq.com/security/ai_guard/)
- AWS AgentCore provides tracing, monitoring, and audit logging in its agent runtime ecosystem. [Docs](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability.html)
- GitHub exposes enterprise agent activity and audit controls; coding-agent products also provide managed execution environments and session records. [GitHub agent activity documentation](https://docs.github.com/en/copilot/how-tos/administer-copilot/manage-for-enterprise/manage-agents/monitor-agentic-activity)
- OpenTelemetry's GenAI semantic conventions define spans for agent and tool execution, creating an interoperability path for execution telemetry. [Tool execution convention](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md)
- Recent research also proposes signed mandates and cryptographic evidence for agent authorization, so those primitives alone are not a defensible uniqueness claim. [Cryptographically verifiable authorization hypothesis](https://arxiv.org/abs/2607.21325) · [Mandato protocol paper](https://arxiv.org/abs/2608.14074)
- NVIDIA OpenShell represents the adjacent sandbox/runtime-containment layer. [Product](https://www.nvidia.com/en-us/ai/openshell/)

**Synthesis:** problem relevance is supported by standards work, surveys, and research on coordination. Differentiation, target buyer, purchase timing, and willingness to pay remain uncertain. A practical wedge to test is a coding-agent workflow whose exported record lets a reviewer independently recompute mandate adherence after the runtime is gone. This is a product hypothesis, not a claim that the capability is unique or market-validated. Compete on a usable end-to-end integration and legible evidence, not broad “agent governance” language alone.
