# Commander Precon League
A self-contained, responsive league website using Python's standard library and SQLite. No external database or package installation required.

## Deploy
Copy this directory to your Docker host. In the directory:

```sh
cp .env.example .env
# edit .env and set a strong ADMIN_PASSWORD
 docker compose up -d --build
```
Open `http://YOUR-HOST:8080`. Sign in using Admin login. The public dashboard is read-only; the administrator registers players, reports games, records swaps, and configures rules. For Dockhand, deploy the compose file with this directory as build context (or use a Git repository containing these files). Supply the same environment variables in Dockhand. For HTTPS behind a reverse proxy, set SECURE_COOKIE=1. Do not expose the site over public plain HTTP. Use a strong password and proxy rate limiting; there is no built-in brute-force protection.

## Defaults
8 weeks, upgrades available from Week 1, $10/week with budget rollover from Week 2 onward, 5 swaps/week, 2 participation points, 3 win points, 2 sportsmanship points. Season settings are editable. Scoring history uses snapshots. Ties in points break on wins; equal points and wins share rank. Game reports store scoring snapshots, so future rule changes do not recalculate earlier games. Game and swap records can be deleted and re-entered. Card names/prices are manually entered; legality, actual deck contents, and game truth are not independently verified. One season per database; public data includes names and deck links. No player accounts or multi-season support yet.

## Persistence
SQLite is stored in the `league-data` named volume. Back up the volume while the service is stopped. Do not run multiple replicas against separate databases. Changing the password does not revoke existing session tokens; clear the sessions table while stopped if revocation is needed.

## Dockhand Git deployment
Use repository `https://github.com/elecompte/PreconLeague.git`, branch `main`, Compose path `compose.yaml`. Set `ADMIN_PASSWORD`, optionally `LEAGUE_PORT` (default 8080) and `SECURE_COOKIE` (1 for HTTPS). Deploy as a Compose stack, not Swarm. Keep the named data volume across redeployments.


## Player accounts
Sign in with username `admin` and the existing `ADMIN_PASSWORD`. On Players, register each player, then expand **Create login for ...** under Player logins. Set a unique username and a temporary password of at least 12 characters. Share credentials privately. Players sign in and use My Profile to edit their display name, starting precon, commander, HTTPS Archidekt/Moxfield deck URL and password. Only admins can record games, upgrades, change rules or manage accounts. Public standings remain readable without login. Account passwords use salted scrypt hashes; sessions expire after seven days. Existing player IDs and results survive automatic schema migration; old admin sessions are invalidated. For internet-facing use, configure HTTPS and SECURE_COOKIE=1. Login throttling uses the immediate client IP (shared behind a proxy).


## Administration
Sign in as `admin` to access the Admin tab. Add/edit/remove/restore players, create or reset their logins, and edit season name, length, default upgrade budget and swap limit, per-week allowances, rollover, rules and scoring. Under **Weekly upgrade limits**, leave either field blank to inherit its default. Week 1 budget expires by default. To carry unused Week 1 budget into Week 2, enable **Roll unused Week 1 budget into Week 2**. The separate rollover setting controls whether unused budget carries forward from Week 2 onward. Swap limits reset every week. Removing a player archives their profile, revokes sessions and hides them from the active standings and future game/upgrade selection. Past game reports and upgrades remain intact. Restore a removed player if a slot is free; their previous login and scores return. There are at most four active players. Game reporting and upgrade recording remain admin-only. Scoring rule edits apply to future game reports, not previous results.


## Precon catalog and artwork
Player and admin profile forms offer a searchable MTGJSON Commander precon catalog (daily disk cache; stale catalog fallback), original commander selection and a Scryfall unique-art picker. Manual entry remains available. Selected artwork is validated server-side against the commander and saved with artist credit. Internet access from the container to mtgjson.com and api.scryfall.com and from browsers to cards.scryfall.io is required. Catalog coverage follows MTGJSON; alternate commanders not in the catalog's commander section may be entered manually. Artwork results use the first Scryfall result page.


The precon picker now searches both deck names and the original commander names indexed from MTGJSON AllDeckFiles.zip. The enriched index is stored in the persistent data volume and refreshed daily. First search may take longer while the archive is downloaded; unavailable commander metadata is explicitly indicated and manual entry remains available. Commander search includes the catalog's commander field, not every possible alternate commander in the 99.


## Server-side artwork caching
All artwork images (standings, existing profile previews and artwork picker) are delivered via the same-origin `/api/art-image` endpoint. JPEG art crops are downloaded only from the fixed Scryfall CDN and cached persistently in `art-cache/` beside the SQLite database (normally `/data/art-cache`). Existing saved image URLs are reused without migration. Public visitors can request saved player artwork; other artwork previews require a login. The browser never needs to connect to Scryfall to display these images, although external card links still open Scryfall. The Docker host must have outbound access to api.scryfall.com and cards.scryfall.io. Cached images continue to work during CDN outages; uncached images require the CDN. Clear the art-cache directory if disk space becomes an issue; images are downloaded again as needed.


### Local-only artwork delivery
Artwork search downloads all returned previews to the persistent `/data/art-cache` folder before returning results. The browser receives only local `/art/<sha256>.jpg` image URLs, with no Scryfall domain embedded in them. Profile saves require successful server-side caching; old profiles are backfilled on state requests. Source URLs are retained privately in SQLite for cache recovery. The static `/art/` handler reads files only and never accesses the internet. Failed downloads are logged to container stdout and reported in the UI. The legacy query endpoint is retained for old browser tabs only.


## PodMetrics integration
Set a shared random secret (at least 32 characters) as `LEAGUE_SYNC_TOKEN` in both applications. In PodMetrics also set `LEAGUE_URL` to the reachable server URL of this app. The integration is disabled when no token is configured. PodMetrics administrators explicitly map each participant to a league player and select a week before syncing. Convoke game IDs and stable manual game UUIDs deduplicate imports. Existing import scoring values and bonus awards are preserved on re-sync; participation and win counts update. The league game detail dialog allows administrators to record additional achievements and penalties. Removing the league marker from PodMetrics removes the corresponding imported league result and points. Ordinary PodMetrics deletions do not automatically delete league results. No external game notes or metadata are sent unless the administrator explicitly syncs a game.


## League branding
In Admin → League branding, upload the approved PNG logo and favicon. The two images are stored at `/data/branding/logo.png` and `/data/branding/icon.png` (relative to DB_PATH). The header, browser tab, and Apple home-screen icon use those local files. Uploads require administrator authentication and support PNG files up to 4 MiB and 2048 pixels per side. The existing data volume preserves branding through deployments. No new environment variables are required.


## Discord profile linking
Create a Discord application at https://discord.com/developers/applications and register the exact HTTPS redirect URL `https://YOUR-LEAGUE-HOST/auth/discord/callback` in OAuth2. Set DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, DISCORD_REDIRECT_URI in Dockhand. Use HTTPS and SECURE_COOKIE=1. Players sign in normally then link Discord under My Profile. Only identify scope is requested. No bot, email, messages or server permissions are needed. Tokens are not persisted; reconnect to refresh the name/avatar. Discord avatars are cached on the server in the existing volume. Linked avatars are public on the league dashboard; imported usernames and alternate names are visible only to the player, admins and the authenticated PodMetrics roster integration. Manual aliases work without Discord configuration. Disconnecting removes the imported matching names and avatar reference, retaining manual aliases. Discord is not a login replacement.


## Discord game creation
The optional league-discord service uses the existing Discord application's bot token and the separately authorized Convoke API key. In the Developer Portal enable Guild Install, install the bot and applications.commands scopes with View Channel, Send Messages and Embed Links. Enable Developer Mode in Discord to copy the server ID and private game channel ID. Set DISCORD_BOT_TOKEN, DISCORD_GUILD_ID, DISCORD_GAME_CHANNEL_ID and CONVOKE_API_KEY in Dockhand; optionally set CONVOKE_TABLE_PASSWORD (shared in the private channel). Never put secrets in source control. Redeploy. The bot registers /league start only in the configured server, accepts it only in the configured channel and from a linked active league player. Only the player invoking the command must link Discord; other players can join via the link without linking. Use /league start with optional week; default is latest recorded game/upgrade week or 1. It creates a private four-seat table only on invocation, posts the returned URL and mentions active players who have linked Discord. Seats cannot be preassigned. There is a persistent two-minute launch cooldown and no automatic retry of creation. Created rooms are not recorded as completed games or awarded points; PodMetrics sync remains unchanged. If any required bot configuration is missing the optional service exits normally. No incoming Discord HTTP endpoint or port is required. Do not set an Interactions Endpoint URL for this gateway bot.


## First login
Admins can save a player username without a password. The player enters that username and creates an 8–128 character password on first login. Existing passwords are retained unless explicitly replaced or reset. A pending username is claimable by anyone who knows it; share privately and have players enroll promptly. For stronger enrollment security, set a temporary password instead. Admin authentication is unchanged.

The sign-in dialog now uses active player cards with cached commander artwork, and a separate administrator option. Player selection resolves the account on the server using its roster ID; usernames and password hashes are not sent to the public browser. Existing username-based API requests remain supported. Unclaimed accounts can be claimed by anyone selecting the player, so use an admin-assigned password if the site is publicly reachable or arrange immediate first login.


## Game point distribution
Administrators can edit exact signed points per achievement and player in the game details matrix. Tap the suggested award to toggle it, adjust by one point or type an exact value. The total updates before saving. Historical rule values and existing scores are retained until edited. Explicit point overrides survive PodMetrics re-sync, even for participation/win scoring; the recorded game winner is independent of the points awarded. Manual adjustments remain available. No schema migration is needed.

Achievement frequency is configurable under Admin → League settings. Once-per-game awards are limited to one occurrence per player; repeatable awards multiply their recorded point value by the number earned (0–100). Participation and victory are once-per-game scoring; recorded winners remain independent. Existing rules without a frequency default to repeatable, except participation/victory. Older custom point values remain unchanged until that cell is edited. Manual adjustment remains unrestricted by achievement frequency.

### Upgrade pricing

Selecting a suggested card in **Card added** fills **Cost ($)** with the lowest available TCGplayer Market Price in USD. **View printing prices** lists paper printings and finishes, and each priced row can replace the cost. The cost can also be edited directly.

Pricing uses the public TCGCSV daily snapshot of TCGplayer product-level USD Market Prices. Scryfall identifies paper printings and maps their products and sets to TCGplayer IDs. Only the `marketPrice` field is used. Product-level quotes do not carry a condition label. Printings without a mapped quote appear without a price, and the cost can be entered manually when the feed is unavailable. No API key is required.
