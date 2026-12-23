# Contributing to Harbor

Use invented identifiers and synthetic records everywhere, including in issues, screenshots, commits, logs and test failures. Do not submit patient information, proprietary messages, credentials, or material copied from an employer or client.

## Report a workflow gap

Describe the order of events using fictional data, the expected worklist state after each event, and what happened. State which policy settings you used. An example that can be reproduced with the synthetic message generator is especially useful.

## Propose a change

1. Start with a small failing test. Keep the accepted [demo assumptions](docs/specs/release1.md) distinct from any new proposal.
2. Follow the setup and test instructions in the [README](README.md). Use disposable database schemas for integration checks.
3. In your pull request, describe the behavior before and after, the tests you ran and any untested paths. Include only synthetic examples.

Please discuss changes that add outside services, network access, data collection or different project licensing before implementing them. Contributions are under the project's [Apache-2.0 license](LICENSE).
