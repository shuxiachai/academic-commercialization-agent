# Support

Thanks for using academic-commercialization-agent. This guide explains where to look first, which details help maintainers reproduce a problem, and how to handle common setup issues.

## Before opening an issue

1. Check the README and the files in `docs/` for the current setup and usage guidance.
2. Search existing issues and pull requests for the same error message or behaviour.
3. Try the smallest input that still shows the problem, such as one sample paper or one API request.
4. Remove API keys, tokens, private paper text and other secrets from logs and screenshots.

## What to include in a report

- The commit or release you are using.
- Your operating system and Python version.
- Whether you ran the project locally, with Docker Compose, or through the web interface.
- The exact command or request you ran.
- The full error message and the step where it appeared.
- The expected result and the result you saw instead.
- Any relevant configuration names, with secret values removed.

## FAQ

### Which parts of the project should I check first?

Start with the README for installation and configuration. The FastAPI service, CrewAI workflow, web interface and benchmark code each have their own entry points, so note which part failed when you report a problem.

### Do I need to share my paper or API key to get help?

No. Do not post private documents or credentials. A short redacted excerpt, the file type, and the error message are usually enough for a first report.

### Why can two runs give different assessments?

Model output can vary between runs and providers. Record the model name, provider, input format and any seed or temperature settings you used so maintainers can compare runs fairly.

### Where should security problems be reported?

Follow `SECURITY.md` instead of opening a public issue with exploit details.

## Troubleshooting

### The application does not start

Confirm that dependencies are installed for the Python version in use, that your environment file is based on `.env.example`, and that no other process is using the configured port. If you use Docker Compose, check the service logs before rebuilding.

### Requests fail with an authentication or provider error

Check that the required provider key is present in your local environment and that the configured model is available to that account. Never paste the key into an issue.

### A paper is not processed as expected

Confirm that the file opens locally, try a smaller or text based sample, and note whether the failure happens during upload, extraction, analysis or report generation.

### Results look incomplete

Check the logs for timed out or failed agent steps, then retry with a smaller input. Include the stage that stopped and any partial output you received.
