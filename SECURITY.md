# Data and execution boundaries

MATE is designed for one trusted Windows account. The launcher binds to loopback and pairs a browser using a short-lived code. Keep the service off public networks. Do not share a pairing URL or run the launcher as Administrator.

## Local storage

The source launcher uses a sibling `Home` directory unless `MATE_CORE_HOME` is set. This directory can contain chats, prompts, drafts, model replies, job files, verification results and launcher state. SQLite chat contents are readable to anyone with file access. Saved API keys and launcher secrets use Windows data protection. Separate provider tools may also keep their own logs.

Quit MATE before backing up its data directory. Protect the backup as carefully as the originals. Deleting a chat cannot retract data already sent to a provider or remove copies outside MATE.

## Before approving a run

- Check every recipient. Online providers can receive the brief, earlier context, files and other workers’ output. A local review can still follow an online planning request.
- Only enable native tools for trusted work. They can have access to files under the Windows account.
- Inspect repair excerpts for secrets and personal information. A request count cannot predict price or internal provider turns.
- Read imported skill text before sharing it. A skill provides instructions and can influence the recipient’s output.

## Generated programs

Treat downloads as untrusted. The [isolated runner](mate/isolated.py) and [browser checks](mate/browsercheck.py) limit the test environment. Opening an exported program yourself runs it with the permissions of the environment you choose. Review the files first and use a disposable machine for sensitive work.

## Reporting a problem

Use a private channel to contact the repository owner. Include the affected revision, a minimal synthetic example and observed behavior. Remove prompts containing real records, cookies, pairing codes, database files, API keys and identifying screenshots. Avoid public issues for sensitive reports.
