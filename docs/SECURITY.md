# Security

The API uses Argon2id, random session tokens stored as hashes, HttpOnly session cookies, SameSite=Lax, HTTPS Secure cookies and revocable database sessions. Login attempts are limited by normalized username and request peer address in Redis. Configure the exact public origin. The reverse proxy should remain the only public entry point.

Admins can access all workspaces. A consultancy can access its registered students, and a student can access their own workspace. Translators are scoped to assigned students. Reviewers are scoped to assigned documents and their submitted versions and source pages. Student and consultancy downloads and exports require an approved version of the current source grouping. Downloads, page thumbnails, versions, jobs, export ZIPs and notification streams enforce these scopes server-side. Storage keys are generated UUIDs. Private volumes must remain outside web static directories.

Uploads have byte, page and image pixel limits. The backend validates signatures and decoder output. Preview and translation inputs are rasterized to remove embedded PDF actions and hidden text from the logical source sent to the model. It follows that fine visual details are constrained by the rendering resolution. The web Word validator checks ZIP bounds, rejects embedded active content and outbound document relationships, and reuses the CLI document checks. LibreOffice runs as a non-root container user with an isolated profile, working directory and timeout.

OpenAI receives page images for segmentation or a rasterized logical PDF for translation. Responses use `store=false`. The translation engine attempts source-file and tool-container deletion. Provider retention depends on project controls and the applicable API policies. Consult the [OpenAI API data controls documentation](https://developers.openai.com/api/docs/guides/your-data).

The current CSP allows inline scripts because Next.js uses inline hydration. The deployment still needs an end-to-end review with actual proxy topology, production TLS, resource constraints, OS isolation for document conversion and provider access. An interrupted paid call may still complete remotely.
