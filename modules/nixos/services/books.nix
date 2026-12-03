{
  config,
  lib,
  pkgs,
  mkProxyHost,
  ...
}:

# books.shimme.rs: Calibre-Web Automated at /, for reading (web reader,
# OPDS, KOReader and Kobo sync), and Shelfmark at /shelfmark/, for finding
# and downloading books. Shelfmark saves into CWA's ingest folder; CWA
# imports from there into its Calibre library and empties the folder.
# Both sign in through kanidm (books_users, books_admins).

let
  domain = "books.shimme.rs";
  cwaPort = 8083;
  shelfmarkPort = 8084;

  # VPN namespace address (VPN-Confinement's default), as in bazarr.nix.
  vpnAddress = "192.168.15.1";

  dataDir = "/var/lib/calibre-web-automated";
  ingestDir = "${dataDir}/ingest";

  # CWA's container and Shelfmark share the ingest folder through the books
  # group, so both need ids that are fixed on the host.
  booksId = 361;

  # The netns shares the host's /etc/hosts, which points id.shimme.rs at
  # 127.0.0.1 for jellyfin's sake. Inside the namespace nothing listens
  # there, so Shelfmark gets a hosts file without it and reaches kanidm by
  # its public address, through the tunnel.
  shelfmarkHosts = pkgs.writeText "shelfmark-hosts" ''
    127.0.0.1 localhost
    ::1 localhost
  '';
in
{
  users.users.cwa = {
    uid = booksId;
    group = "books";
    isSystemUser = true;
  };
  users.users.shelfmark = {
    group = "books";
    # media: read completed Soulseek downloads from /var/lib/slskd/downloads.
    extraGroups = [ "media" ];
    isSystemUser = true;
  };
  users.groups.books.gid = booksId;

  # The library lives on the local disk, not the storage box: it is a SQLite
  # database (metadata.db) that CWA writes on every import, which does not
  # get along with CIFS locking, and the ingest watcher needs inotify.
  # setgid on ingest keeps Shelfmark's files in books, so CWA may delete
  # them after importing.
  systemd.tmpfiles.rules = [
    "d ${dataDir} 0755 root root -"
    "d ${dataDir}/config 0750 cwa books -"
    "d ${dataDir}/library 0775 cwa books -"
    "d ${ingestDir} 2775 cwa books -"
  ];

  # Kanidm sign-in is set in CWA's admin panel (stored in its app.db):
  #   Basic Configuration > Feature Configuration > Login type: Use OAuth
  #   OAuth Settings: Metadata URL
  #     https://id.shimme.rs/oauth2/openid/books/.well-known/openid-configuration
  #     Client ID books, secret from /run/agenix/kanidm-oauth2-books-secret,
  #     scopes "openid profile email groups",
  #     Redirect Host https://books.shimme.rs,
  #     admin group books_admins@id.shimme.rs
  #   Security Settings: OAuth group-based admin role management on
  virtualisation.oci-containers.containers.calibre-web-automated = {
    image = "docker.io/crocodilestick/calibre-web-automated:latest";
    ports = [ ];
    # Host network like the other containers here: it listens on 8083,
    # which the firewall keeps private, and reaches kanidm through nginx
    # via the 127.0.0.1 entry in /etc/hosts.
    extraOptions = [ "--network=host" ];
    environment = {
      PUID = toString booksId;
      PGID = toString booksId;
      TZ = config.time.timeZone;
      CWA_PORT_OVERRIDE = toString cwaPort;
      # nginx is the only proxy in front of it.
      TRUSTED_PROXY_COUNT = "1";
    };
    volumes = [
      "${dataDir}/config:/config"
      "${dataDir}/library:/calibre-library"
      "${ingestDir}:/cwa-book-ingest"
    ];
  };

  services.shelfmark = {
    enable = true;
    environment = {
      # Inside the VPN namespace; nginx proxies to this address.
      FLASK_HOST = vpnAddress;
      FLASK_PORT = shelfmarkPort;
      URL_BASE = "/shelfmark/";
      TZ = config.time.timeZone;

      INGEST_DIR = ingestDir;

      # byparr (media/byparr.nix) solves Cloudflare challenges; it runs in
      # the same namespace, so it is on the namespace's own loopback.
      USING_EXTERNAL_BYPASSER = "true";
      EXT_BYPASSER_URL = "http://127.0.0.1:8191";

      # Kanidm only. Set here, these are locked in Shelfmark's settings UI.
      AUTH_METHOD = "oidc";
      OIDC_DISCOVERY_URL = "https://id.shimme.rs/oauth2/openid/shelfmark/.well-known/openid-configuration";
      OIDC_CLIENT_ID = "shelfmark";
      OIDC_ADMIN_GROUP = "books_admins@id.shimme.rs";
      OIDC_BUTTON_LABEL = "Sign in with shimme.rs";
      DISABLE_LOCAL_AUTH = "true";
      OIDC_AUTO_REDIRECT = "true";

      # Requests stay on, but the policy for both content types is Download:
      # Shelfmark treats them as already approved instead of queueing them for
      # an admin. Set here, so per-user overrides can only be more restrictive.
      REQUESTS_ENABLED = "true";
      REQUEST_POLICY_DEFAULT_EBOOK = "download";
      REQUEST_POLICY_DEFAULT_AUDIOBOOK = "download";

      # Anna's Archive is behind DDoS-Guard and currently answers the bypasser
      # with its JS challenge, so leave AA_MIRROR_URLS empty to skip it and let
      # Direct Download use OceanofPDF (which byparr does clear).
      DIRECT_DOWNLOAD_ENABLED = "true";
      AA_MIRROR_URLS = "";
      OCEANOFPDF_MIRROR_URLS = "https://oceanofpdf.com";

      # Libgen has its own plain-HTTP catalogue search, which works without a
      # bypasser. The la/gl/vg mirrors fail over when one hits its DB limit.
      LIBGEN_SEARCH_ENABLED = "true";
      LIBGEN_MIRROR_URLS = "https://libgen.li,https://libgen.la,https://libgen.gl,https://libgen.vg";
      # Open the release modal on the fast source first; Soulseek, IRC,
      # Direct Download (OceanofPDF) and Prowlarr are available as tabs.
      DEFAULT_RELEASE_SOURCE = "libgen";

      # PDF is off by default in Shelfmark, but many older/political texts only
      # exist as PDF, and CWA imports them fine.
      SUPPORTED_FORMATS = "epub,mobi,azw3,pdf,fb2,djvu,cbz,cbr";

      # Soulseek via the slskd instance (media/slskd.nix), which runs in the
      # same VPN namespace, so its API is on the namespace loopback. Both
      # processes see /var/lib/slskd/downloads at the same path; slskd creates
      # the per-download folders under "shelfmark/". The API key is injected
      # from the slskd secret in ExecStart below.
      SLSKD_ENABLED = "true";
      SLSKD_URL = "http://127.0.0.1:5030";
      SLSKD_ISOLATE_DOWNLOADS = "true";
      SLSKD_DESTINATION_PREFIX = "shelfmark";
      SLSKD_SEARCH_TIMEOUT = "20";

      # IRC Highway #ebooks archive (TLS + outbound DCC over the VPN).
      IRC_SERVER = "irc.irchighway.net";
      IRC_PORT = "6697";
      IRC_USE_TLS = "true";
      IRC_CHANNEL = "ebooks";
      IRC_NICK = "shimmers_books";
      IRC_SEARCH_BOT = "search";
    };
  };

  systemd.services.shelfmark = {
    # Downloads go out through the VPN, like the other downloaders.
    vpnConfinement = {
      enable = true;
      vpnNamespace = "wg";
    };

    serviceConfig = {
      # A fixed user in books (instead of the module's DynamicUser), with a
      # group-writable umask, so CWA can take the files over. PrivateUsers
      # would unmap the supplementary media group needed for slskd downloads.
      DynamicUser = lib.mkForce false;
      PrivateUsers = lib.mkForce false;
      User = "shelfmark";
      Group = "books";
      UMask = lib.mkForce "0002";
      ReadWritePaths = [
        ingestDir
        "/var/lib/slskd/downloads"
      ];
      BindReadOnlyPaths = [ "${shelfmarkHosts}:/etc/hosts" ];

      # Shelfmark has no *_FILE variables; the secrets come in via
      # LoadCredential (read as root, so the other modules' copies are shared).
      LoadCredential = [
        "oidc-client-secret:${config.age.secrets.kanidm-oauth2-shelfmark-secret.path}"
        "slskd-env:${config.age.secrets.slskd-env.path}"
      ];
      ExecStart = lib.mkForce (
        pkgs.writeShellScript "shelfmark-start" ''
          OIDC_CLIENT_SECRET="$(< "$CREDENTIALS_DIRECTORY/oidc-client-secret")"
          export OIDC_CLIENT_SECRET
          SLSKD_API_KEY="$(${pkgs.gnused}/bin/sed -n 's/^SLSKD_API_KEY=//p' "$CREDENTIALS_DIRECTORY/slskd-env")"
          export SLSKD_API_KEY
          exec ${lib.getExe config.services.shelfmark.package} \
            -b ${vpnAddress}:${toString shelfmarkPort}
        ''
      );
    };
  };

  my.vpn = {
    confinedServices = [ "shelfmark" ];
    ports = [ shelfmarkPort ];
  };

  age.secrets = {
    kanidm-oauth2-books-secret = {
      file = ../../../hosts/shimmers/secrets/kanidm-oauth2-books-secret.age;
      owner = "kanidm";
      group = "kanidm";
    };
    kanidm-oauth2-shelfmark-secret = {
      file = ../../../hosts/shimmers/secrets/kanidm-oauth2-shelfmark-secret.age;
      owner = "kanidm";
      group = "kanidm";
    };
  };

  services.nginx.virtualHosts.${domain} = lib.mkMerge [
    (mkProxyHost {
      port = cwaPort;
      # Book uploads through CWA's web UI.
      locationExtraConfig = ''
        client_max_body_size 500M;
      '';
    })
    {
      locations."= /shelfmark".return = "301 /shelfmark/";
      # Shelfmark serves everything under its base path itself, so the URI
      # goes through unchanged. Reached through the namespace's address: the
      # port mapping is a PREROUTING DNAT, which nginx's own connections
      # never pass through. Release searches that first solve a challenge
      # can take minutes, past nginx's default 60s.
      locations."/shelfmark/" = {
        proxyPass = "http://${vpnAddress}:${toString shelfmarkPort}";
        proxyWebsockets = true;
        extraConfig = ''
          proxy_read_timeout 600s;
          proxy_send_timeout 600s;
          proxy_buffering off;
        '';
      };
    }
  ];
}
