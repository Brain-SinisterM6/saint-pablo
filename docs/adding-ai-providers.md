# Adding an AI provider to St.Pablo

St.Pablo needs a key from an AI provider to answer you. A key is like a password that lets St.Pablo use the provider's AI on your behalf. You can add one from the browser or from the terminal. Both do the same thing.

**Where your key goes:** your computer's password store (on Ubuntu, "Passwords and Keys"). It is never written to a file, never shown again, and never sent anywhere except to the provider it belongs to.

## 1. Choose a provider

| Provider | Price | Where to get a key |
|---|---|---|
| Google Gemini | Free tier (recommended to start) | https://aistudio.google.com/apikey |
| Groq | Free tier, very fast | https://console.groq.com/keys |
| Cerebras | Free tier, very fast | https://cloud.cerebras.ai |
| Cloudflare Workers AI | Free daily allowance; also needs your Account ID | https://dash.cloudflare.com/profile/api-tokens |
| OpenRouter | Free models with a daily limit | https://openrouter.ai/keys |
| NVIDIA NIM | Free credits for developers | https://build.nvidia.com/settings/api-keys |
| OpenAI | Paid | https://platform.openai.com/api-keys |
| Claude (Anthropic) | Paid | https://console.anthropic.com/settings/keys |
| DeepSeek | Paid; your data is stored in China | https://platform.deepseek.com/api_keys |
| Other | Any provider with an OpenAI-compatible address | Your provider's website |

To get a key: open the link, sign in (or create a free account), click **Create API key**, and copy it. Keep the page open until you have pasted the key into St.Pablo: most providers show it only once.

## 2a. Add it from the browser

1. Start the web page: open a terminal and run `stpablo serve`.
2. Open **http://127.0.0.1:8080** in your browser.
3. Click **AI providers** in the left menu (on a phone-sized window, open the menu first with the ☰ button).
4. Under **Add a key**:
   1. **Choose a provider** from the list. The link under it takes you to where you get the key.
   2. For **Cloudflare**, also fill in your **Account ID** (dash.cloudflare.com, Overview page, right side).
   3. For **Other**, fill in the provider's **address** (it starts with `https://`) and a **model** name.
   4. **Paste the key.**
   5. Leave **Model** empty to use the suggested one.
5. Click **Save and test**. St.Pablo saves the key and sends one tiny test message:
   - **"Saved. It works"**: you're done. Close the window and start typing.
   - **"Saved, but the test failed"**: read the reason (see "If something goes wrong" below).

The list at the top shows every provider with a saved key. **Use** switches to it; **Remove** deletes its key.

The form works only on the computer running St.Pablo. If you started it with `stpablo serve --lan`, other people on your network can chat but cannot see or change keys.

## 2b. Add it from the terminal

1. Open a terminal and run:
   ```
   stpablo key add
   ```
2. **Step 1. Choose a provider:** type its number from the list and press Enter.
3. **Step 2. Get a key:** St.Pablo shows the link. Open it, create a key and copy it.
   - Cloudflare: St.Pablo also asks for your Account ID.
   - Other: St.Pablo asks for the provider's address and a model name.
4. **Step 3. Paste the key** and press Enter. Nothing appears while you paste: that is normal, it hides the key.
5. **Step 4. Test:** St.Pablo sends one tiny message. "works" means you're done. Start St.Pablo with `stpablo`.

Other terminal commands:

| Command | What it does |
|---|---|
| `stpablo key` | Lists providers: which have a key and which is in use (never the keys themselves) |
| `stpablo key use groq` | Switches to a provider whose key is already saved |
| `stpablo key test` | Checks that the provider in use still works |
| `stpablo key set gemini --model gemini-3-flash-preview` | Saves a key again, optionally with another model |
| `stpablo models` | Lists the models your provider offers |
| `stpablo key remove groq` | Deletes a key |
| `stpablo key import Keys.txt` | Imports several keys from a text file (one `provider=key` per line), then wipes and deletes the file |

## Several keys: St.Pablo carries on when one runs out

Save keys for two or more providers. The one you chose with **Use** (or `stpablo key use`) is asked first. When its free quota is used up, it has no credit, or it answers with an error, St.Pablo says so in one line and gives the same question to your next saved provider, in the order of the table above. The conversation carries on where it was. A refused key or no internet connection is never hidden this way: you see the problem.

**Advanced:** [Free Claude Code](https://github.com/alishahryar1/free-claude-code) is a separate program that runs in front of many providers on your computer. St.Pablo can use it through **Other** (its local address, `http://localhost:...`). It is not part of St.Pablo: check its licence and each provider's terms yourself, especially before using several keys from the same provider.

## If something goes wrong

| St.Pablo says | What to do |
|---|---|
| "the AI provider refused your key" | The key was copied wrongly or was deleted. Create a new one and add it again. |
| "the AI provider does not know this model" | Providers retire models. Run `stpablo models` and set a current one with `stpablo key set <provider> --model <name>`, or type it in the browser form's Model field. |
| "the free quota is used up for now" | Add a second provider (see above) so St.Pablo carries on by itself. Or wait (free quotas reset daily or every minute), or switch to another provider with **Use** / `stpablo key use`. |
| "your account ... has no credit left" | Paid providers (DeepSeek, OpenAI, Claude) need credit on your account. Top it up on their website, or use a free one. |
| "cannot reach the AI provider" | Check your internet connection. |
| "no password store St.Pablo can use" | On Ubuntu, open **Passwords and Keys** and make sure the "Login" keyring exists and is unlocked, then try again. |
| "AI keys can only be changed on the computer running St.Pablo" | Open the page at http://127.0.0.1:8080 on that computer, or use `stpablo key add` there. |
