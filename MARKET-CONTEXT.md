# Causalmesh: market context and product vision

## The vision

**A world where people can delegate consequential work to agents without delegating blind trust.**

Causalmesh is the accountability layer for autonomous work: it connects who authorized an agent, what authority the agent received, what it attempted, what the system allowed, what changed, and evidence that an independent party can verify later.

The product is not another agent that reasons about policy. It is infrastructure around agents: deterministic rules outside the model's reasoning loop, enforceable at the action boundary, with a record of both decisions and outcomes. The long-term ambition is to make accountable execution a normal property of agent systems, much as identity, permissions, and observability are normal properties of cloud systems.

## Why this matters now

Agent systems are moving from answering questions to using tools, editing shared resources, calling APIs, and delegating to other agents. That creates a gap between **what an agent can do**, **what it was authorized to do**, and **what an operator can later prove happened**.

Several signals support the problem space:

- **[HIGH] Identity and authorization are becoming explicit engineering questions.** NIST's NCCoE concept work and its public-comment summary cover agent identity, least privilege, delegation, human approval, audit, and non-repudiation. The summary also describes multi-agent use, software development, and authority crossing trust boundaries. NIST's later design tenets add distinct agent identities, authority attenuation, deterministic decisions, separation of policy from model reasoning, and tamper-evident evidence. These are design directions, not a product endorsement or certification requirement. [NIST concept paper](https://csrc.nist.gov/pubs/other/2026/02/05/accelerating-the-adoption-of-software-and-ai-agent/ipd) · [NIST stakeholder summary](https://pages.nist.gov/nccoe-ai-identity/summary-of-comments.html) · [NIST design tenets](https://www.nist.gov/blogs/cybersecurity-insights/design-tenets-agent-identity-management-systems)
- **[MED] Permission and ownership gaps are reported by enterprise survey respondents.** The Cloud Security Alliance's sponsor-commissioned survey reports decentralized agent adoption, unclear ownership, and agents exceeding intended permissions. This indicates a plausible problem, but does not establish how many buyers will purchase a standalone product. [CSA survey summary](https://cloudsecurityalliance.org/artifacts/enterprise-ai-security-starts-with-ai-agents)
- **[HIGH] Multi-agent software development has measurable coordination failure modes in benchmarks.** CooperBench examines expectation, communication, and commitment failures; AsynCodeBench measures dependencies as well as task outcomes. These studies motivate better measurements and controls, but their results are bounded to benchmark settings and do not establish production productivity gains. [CooperBench](https://arxiv.org/abs/2601.13295) · [AsynCodeBench](https://arxiv.org/abs/2609.32662)
- **[HIGH] Adjacent layers already exist and are converging.** Agent frameworks provide orchestration and human review; OpenTelemetry captures agent and tool spans; cloud and security platforms offer runtime policies, traces, and audit controls; sandboxes constrain execution. Causalmesh must interoperate with these layers and prove a distinct cross-platform value. [OpenTelemetry GenAI tool convention](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md) · [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) · [AWS AgentCore observability](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability.html) · [Microsoft Agent Governance Toolkit](https://github.com/microsoft/agent-governance-toolkit)

**The market need is more established than the standalone buying case.** Platform bundling, integration friction, and unclear budget ownership are central risks. No cited market research establishes Causalmesh demand or willingness to pay; the customer profiles below are hypotheses to validate.

## The product thesis

Agents need more than a prompt that says “be careful,” a trace that explains an action after the fact, or an identity token that grants broad access. A trusted execution system should connect five things:

1. **Mandate:** the task, initiating person or system, intended outcome, constraints, and expiry.
2. **Identity and delegation:** which agent or subagent acts, on whose authority, and with what attenuated scope.
3. **Decision:** a deterministic policy outcome before a consequential action reaches the resource.
4. **Coordination:** shared-resource ownership, dependencies, and commitments that are visible and enforceable where needed.
5. **Evidence:** a verifiable record linking mandate, identity, policy version, decision, action, and observed result.

This is **accountable agent execution**. It sits between orchestration and the systems agents affect. Causalmesh should provide the common authority and evidence model, then integrate with the identity provider, agent framework, sandbox, tools, and telemetry stack already in use.

### Strategic focus

- **Wedge:** software-development agents and multi-agent work, where tool calls and shared resources are concrete and reproducible.
- **Expansion:** other agents that perform consequential work through APIs and tools, once the identity, authorization, evidence, and integration model is proven.
- **Long-term ambition:** portable authority and evidence across agents, runtimes, organizations, and trust domains.

### Positioning statement

For teams building or operating autonomous agents that can change real systems, Causalmesh is the open accountability infrastructure that binds delegated authority to runtime decisions and verifiable outcomes. It helps teams define what an agent may do, enforce those limits at execution, coordinate shared work, and produce evidence that travels beyond the agent's own logs.

Unlike an orchestration framework, Causalmesh governs authority and evidence across execution. Unlike an observability product, it can make a decision before a routed action runs. Unlike an identity provider or sandbox, it connects identity and constraints to the task, decision, and result. Those distinctions are the product bet; cross-platform superiority must be demonstrated, not assumed.

## Ideal customer profile: working hypothesis

The best first commercial audience is likely **agent-platform builders and AI developer-tool companies** whose products run coding agents across multiple tools or runtimes. They have an integration surface, a technical buyer, and a product reason to differentiate on trust, permissions, and evidence.

The next likely audience is **platform and security teams deploying coding agents across an organization**, especially when agents can write code, access internal systems, or trigger deployments across more than one vendor or framework.

Researchers and benchmark teams are a valuable community and evidence channel, but are less likely to be the first recurring-revenue segment.

See [docs/ICP.md](docs/ICP.md) for profile details, buying roles, triggers, alternatives, assumptions, and discovery questions.

## Messaging guardrails

- Lead with the future outcome: **delegated autonomy with explicit authority and proof**. Avoid describing the vision as only a policy gate, logger, or coding-agent coordination plugin.
- Be specific about the product boundary: Causalmesh governs actions that pass through an integrated enforcement point. It cannot promise control over unmediated tools or code execution.
- Present cryptographic evidence as a way to verify record integrity and provenance under defined trust assumptions. A signature does not prove the agent was honest, the event stream complete, or the action safe.
- Treat prompt injection, sandboxing, IAM, policy enforcement, audit, and coordination as complementary controls. Do not claim a policy layer alone makes an agent safe.
- Describe research results as evidence from their stated methods and settings. Do not generalize mock-agent pilots or benchmark results into claims about real-world productivity or safety.
- Do not claim regulatory compliance, certification, an adopted standard, or unique market position. Standards work informs the design; it does not certify the product.
- Market surveys and official standards activity show attention to the problem, not customer intent, budget, or product-market fit.

## Short-form narrative

**People will delegate more work to agents. Causalmesh makes that delegation accountable: authority is explicit before action, coordination is visible while work happens, and evidence can be checked after the fact.**

*Research and product framing current to 2026-12-08. Confidence describes support for the cited observation, not confidence that Causalmesh will win the market.*
