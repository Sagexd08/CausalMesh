# Causalmesh ICP profiles

**Status: hypotheses for customer discovery.** No customer interviews, purchase data, or validated willingness-to-pay evidence were available for this profile. The research supports a problem space, not a proven buyer. Market framing is in [MARKET-CONTEXT.md](../MARKET-CONTEXT.md); the product definition is in [PRD-accountable-agent-execution.md](PRD-accountable-agent-execution.md).

## Recommended beachhead: agent-platform and AI developer-tool builders

| Dimension | Profile hypothesis |
|---|---|
| **Organization** | An AI coding-agent vendor, agent runtime/platform company, or AI-native developer-tool vendor building for professional software teams. Likely small-to-mid-sized product engineering organization moving from pilots into customer-controlled or enterprise deployments. Size and revenue thresholds are unvalidated. |
| **Operating environment** | Multiple agent roles or providers; tool use across repositories, CI/CD, issue trackers, and internal APIs; a mix of framework-specific controls and custom glue. |
| **Trigger** | A customer asks for permission controls, attributable agent identity, incident evidence, approval workflow, or interoperability with an enterprise security stack; or the vendor is moving agents from supervised demos to sustained execution. |
| **Primary job** | Let customers delegate software work while the platform can show the authority behind each consequential action and explain the decision and outcome. |
| **Champion / user** | Staff engineer or lead responsible for agent runtime, platform, developer infrastructure, or AI security. |
| **Economic buyer** | CTO, VP Engineering, VP Product, or business-line leader responsible for the agent product. The likely budget source (platform engineering vs product R&D vs security) needs discovery. |
| **Success outcome** | Shorter enterprise security reviews; less custom policy/evidence plumbing per integration; lower time to investigate a disputed or failed run; clear differentiation that increases trust and adoption. These are hypotheses, not measured benefits. |
| **Why this is a plausible first fit** | A developer-tool vendor can integrate infrastructure into its product and may gain customer value from a coherent cross-runtime model. The product can be evaluated technically without a large organization's procurement process. |
| **Disqualifiers** | Single-agent, read-only use; one provider's built-in controls already satisfy requirements; no ability to put an enforcement point on the execution path; no customer demand for authority/evidence; or a need for a full compliance suite immediately. |

## Secondary profile: enterprise AI platform and security teams

| Dimension | Profile hypothesis |
|---|---|
| **Organization** | Mid-market or enterprise organization building internal agents across software engineering or other operational workflows. Higher fit where several teams, frameworks, clouds, or model providers are involved. |
| **Operating environment** | Agents with write access to source code, deployment systems, sensitive data, or business APIs; established IAM, SIEM, policy, and incident-response processes. |
| **Trigger** | Expanding autonomy or tool access; agent-related incident or near miss; unclear attribution across subagents; a customer/auditor request for a defensible activity record; platform consolidation across several runtime vendors. |
| **Primary job** | Establish consistent authority and evidence controls without replacing existing IAM, orchestration, observability, or sandbox systems. |
| **Champion / user** | AI platform engineer, developer-platform lead, security architect, or AI security engineer. |
| **Economic buyer** | Head of platform engineering, CISO delegate, or AI platform owner; budget authority and procurement path require validation. |
| **Success outcome** | Consistent policy coverage across selected runtimes; clear mapping from initiating user to agent and delegated scope; faster incident review; evidence that can be exported and verified. |
| **Why this is a plausible segment** | NIST's agent identity work names software development/deployment as an enterprise use case; surveys report ownership and permission issues. Neither source proves that this segment wants a standalone vendor. |
| **Disqualifiers** | Existing platform-native controls already cover all relevant systems; agents cannot be instrumented or gated; buyer needs certified compliance or broad endpoint controls from day one; no owner for policy operations. |

## Community and influence profile: researchers and benchmark teams

AI systems researchers, agent-evaluation groups, and benchmark maintainers need controlled experiments, replayable artifacts, and measures that separate task quality from coordination quality. They may adopt the open-source harness, cite results, and shape standards, but should be treated as a credibility and adoption channel until a paying workflow is established.

## Buyer journey and proof required

1. **Awareness:** “Our agents can act, but the control and evidence story is fragmented.” Confirm this language in interviews; do not assume survey concern translates to urgency.
2. **Evaluation:** prospect identifies one workflow, the tools it touches, and where authority and evidence fail today. Demonstrate one integrated path end to end.
3. **Technical validation:** show policy coverage, latency, failure behavior, resource controls, and evidence verification; establish exactly which actions are mediated and which are not.
4. **Security review:** explain identity binding, key lifecycle, data retention, deployment boundary, tenant separation, threat model, and integration with existing IAM/SIEM.
5. **Purchase:** quantify a real cost such as integration effort, incident investigation time, customer review delay, or coordination rework. Do not use abstract “trust” alone as ROI.

## Alternatives customers may choose

- Keep agents human-supervised and accept manual review overhead.
- Use the controls bundled with the agent vendor, cloud, or developer platform.
- Add framework-specific hooks, custom middleware, identity policies, SIEM logging, and a sandbox separately.
- Buy an agent security or governance platform.
- Reduce autonomy, restrict tool access, or decide the use case is not worth governing.

The competitive bar is a coherent advantage across integrations, decision quality, deployability, and evidence—not simply having allow/deny rules or logs. Microsoft Agent Governance Toolkit, GitHub Copilot controls, AWS AgentCore, Datadog AI Guard, OpenTelemetry instrumentation, and NVIDIA OpenShell illustrate adjacent or overlapping capabilities. See the [product research links](../MARKET-CONTEXT.md#why-this-matters-now) and PRD.

## Discovery questions

- Which agent actions can currently change something consequential, and where are they executed?
- Who authorizes the task, who owns the agent, and can that authority be traced through subagents?
- Which tool calls can bypass today's policy and audit path?
- What evidence is retained, who can modify it, and what does an investigator need to establish after a failed run?
- When has a policy, audit, or coordination gap delayed a rollout, customer review, incident investigation, or deployment?
- Which built-in controls are considered sufficient, and what remains uncovered across vendors or frameworks?
- Who would own a new layer operationally and which budget could pay for it?
- What would be a convincing pilot result, and what would cause the team to reject the product?

## Assumptions to validate first

1. Agent-product vendors have a compelling customer-facing reason to embed portable authority and evidence controls.
2. Cross-runtime interoperability is painful enough to justify a standalone layer despite platform bundling.
3. Buyers value evidence that is independently verifiable, rather than ordinary vendor logs plus SIEM retention.
4. Coding-agent workflows are an effective starting wedge for a model that can later govern other tool-using agents.
5. A deployable product can collect enough context for deterministic decisions without storing sensitive prompts or creating intolerable latency.
6. The buyer is reachable through technical design partners before the product has enterprise-scale certifications and integrations.
