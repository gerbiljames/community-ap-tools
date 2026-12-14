# Logging in

The lobby only does Discord login in a browser, so `cap login` uses the browser flow other command line tools use: OAuth 2.0 for native apps (RFC 8252) with PKCE, done with [Authlib](https://authlib.org):

1. `cap` listens on `127.0.0.1` and opens the lobby's `/auth/tool/authorize` page.
2. You log in with Discord there if you aren't already. The page names the login ("cap on <your computer>") and you confirm.
3. The lobby sends your browser back to `cap` with a one-time code, valid for two minutes.
4. `cap` exchanges the code for a token, with a secret that never went through the browser, and keeps the token in `credentials.json`.

The token can only read: `cap` can see the rooms, YAMLs and apworlds you can see, but can't change anything on the lobby. It stops working once it hasn't been used for 90 days. To end it sooner:

- `cap logout` revokes it on the lobby (RFC 7009) and deletes it here. Logging in again also logs out the login it replaces.
- The lobby's **Tool logins** page (`/auth/tokens`, in the menu) lists your tools' logins and can log any of them out, for example one on a computer you no longer have.

This needs a lobby with these routes (the `cli-login` branch of Archipelago-lobby).
