### Building and running your application

Before starting the bot, create a `.env` file in the project root containing your Discord bot token (required by `compose.yaml`):
```env
DISCORD_TOKEN=your_bot_token_here
```

**Production / Raspberry Pi (pull pre-built image + Watchtower auto-updates):**
```bash
docker compose pull
docker compose up -d
```

**Development / local build (skip Watchtower so your local image isn't overwritten):**
```bash
docker compose up --build server
```

### Deploying your application to the cloud

First, build your image, e.g.: `docker build -t myapp .`.
If your cloud uses a different CPU architecture than your development
machine (e.g., you are on a Mac M1 and your cloud provider is amd64),
you'll want to build the image for that platform, e.g.:
`docker build --platform=linux/amd64 -t myapp .`.

Then, push it to your registry, e.g. `docker push myregistry.com/myapp`.

Consult Docker's [getting started](https://docs.docker.com/go/get-started-sharing/)
docs for more detail on building and pushing.

### References
* [Docker's Python guide](https://docs.docker.com/language/python/)