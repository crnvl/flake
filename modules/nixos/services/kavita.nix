{
  config,
  mkProxyHost,
  ...
}:

let
  domain = "books.shimme.rs";
  port = 5000;
in
{
  services.kavita = {
    enable = true;

    settings = {
      IpAddresses = "127.0.0.1";
      Port = port;

      # Only the provider lives in appsettings.json. Everything else about
      # OIDC (provisioning, role sync, the claim name) is kept in Kavita's
      # database and set once under Settings > OpenID Connect; see the
      # kavita client in kanidm.nix for the values.
      # Kavita sends an S256 PKCE challenge, so PKCE stays enforced. It
      # asks only for the scopes kanidm advertises (openid, profile, email).
      OpenIdConnectSettings = {
        Authority = "https://id.shimme.rs/oauth2/openid/kavita";
        ClientId = "kavita";
        Secret = "@oidc_client_secret@";
      };
    };

    credentials = {
      token_key = config.age.secrets.kavita-token-key.path;
      # Read via LoadCredential (as root), so kanidm's copy is shared.
      oidc_client_secret = config.age.secrets.kanidm-oauth2-kavita-secret.path;
    };
  };

  age.secrets.kavita-token-key.file = ../../../hosts/shimmers/secrets/kavita-token-key.age;
  age.secrets.kanidm-oauth2-kavita-secret = {
    file = ../../../hosts/shimmers/secrets/kanidm-oauth2-kavita-secret.age;
    owner = "kanidm";
    group = "kanidm";
  };

  # Books live under media/books on the storage box, 0664/0775 jellyfin:media
  # like the rest of it. Reading only needs the world bits; media lets Kavita
  # write too, should it ever want to (it keeps covers and its database in
  # /var/lib/kavita).
  users.users.kavita.extraGroups = [ "media" ];

  systemd.services.kavita = {
    unitConfig.RequiresMountsFor = [ "/mnt/chroma" ];
    # Kavita fetches kanidm's discovery document at startup; without it the
    # OIDC login button stays hidden until the next restart.
    after = [ "kanidm.service" ];
    wants = [ "kanidm.service" ];
  };

  # Kavita trusts X-Forwarded-* from loopback (ASP.NET's default known
  # proxy), so it builds https:// redirect URIs behind nginx.
  services.nginx.virtualHosts.${domain} = mkProxyHost { inherit port; };
}
