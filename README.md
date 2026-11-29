# MailMind

MailMind is a self-hosted AI email assistant development preview built with Python, FastAPI, Gmail API, Google Gemini and SQLite.

## Features in the source

- Context-aware email drafting, refinement and intent recognition
- Gmail search, inbox analysis and follow-up suggestions
- Draft creation, sending, bulk email workflows and scheduling
- Organization administration, shared templates, knowledge base and usage analytics

These features have not been end-to-end validated in this release.

## Local setup

1. Install Python 3.11 or newer and create a virtual environment.
2. Install dependencies: `python -m pip install -r requirements.txt`.
3. In Google Cloud, enable Gmail API, configure the OAuth consent screen and create a Web application OAuth client. Register `http://localhost:8000/auth/callback` as an authorized redirect URI. Save the downloaded client JSON as `credentials.json` locally. Add your account as a test user if required.
4. Obtain a Gemini API key. Set the environment variables in your shell using `.env.example` as a reference (the app does not automatically load .env files). For PowerShell, for example: `$env:SUPER_ADMIN_EMAIL = "your-email@example.com"` and `$env:GEMINI_API_KEY = "your-key"`. Never commit actual keys.
5. For local HTTP OAuth testing only, set `OAUTHLIB_INSECURE_TRANSPORT=1` in your shell if required. Never enable this on a deployed service.
6. Run `python -m uvicorn main:app --host 127.0.0.1 --port 8000`. Open http://localhost:8000 and sign in with the configured administrator account. The database is created automatically.

## Privacy and security

This is an experimental local development release, not a production-ready service. Gmail OAuth scopes permit reading, composing and sending mail. Email content may be transmitted to Gemini. OAuth tokens and organization API keys are stored in SQLite without application-level encryption. Use a dedicated test account and non-sensitive messages. Review authorization, CSRF, token storage, session security, AI data handling and sending controls before deployment. Never expose the local server to the public internet.

## Contributing

See CONTRIBUTING.md. No adoption or download metrics are claimed.

## License

MIT license, subject to the repository owner's confirmation of rights to all included source and assets.
