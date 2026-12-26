let
  keys = import ./keys.nix;
  users = builtins.attrValues keys.users;

  perHost = {
    shimmers = [
      "kanidm-idm-admin-password"
      "kanidm-admin-password"
      "kanidm-oauth2-jellyfin-secret"
      "kanidm-oauth2-catshift-secret"
      "kanidm-oauth2-vaultwarden-secret"
      "kanidm-oauth2-nextcloud-secret"
      "kanidm-oauth2-grafana-secret"
      "kanidm-oauth2-lily-git-secret"
      "kanidm-oauth2-aurral-secret"
      "kanidm-oauth2-infer-secret"
      "kanidm-oauth2-slots-secret"
      "kanidm-oauth2-books-secret"
      "kanidm-oauth2-shelfmark-secret"
      "aurral-env"
      "kanidm-oauth2-navidrome-secret"
      "oauth2-proxy-cookie-secret"
      "navidrome-lastfm-env"
      "grafana-secret-key"
      "grafana-admin-password"
      "alertmanager-env"
      "mullvad-wg.conf"
      "caelo-env"
      "chroma-smb"
      "radarr-api-key"
      "sonarr-api-key"
      "bazarr-api-key"
      "bazarr-password-md5"
      "bazarr-opensubtitlescom-username"
      "bazarr-opensubtitlescom-password"
      "bazarr-subdl-api-key"
      "bazarr-subsource-api-key"
      "jellyfin-api-key"
      "media-janitor-webhook"
      "decluttarr-env"
      "lidarr-env"
      "slskd-env"
      "vaultwarden-env"
      "oura-env"
      "location-env"
      "proxyagain-deploy-key"
      "infer-deploy-key"
      "slots-deploy-key"
      "slots-discord-webhook"
      "slots-40c3-signup-code"
      "unuo-deploy-key"
      "vaultwarden-borg-passphrase"
      "nextcloud-admin-password"
      "maddy-rxby-password"
      "wireguard-webcam-key"
      "d3nav-key"
      "d3nav-upstream-login"
    ];

  };
in
builtins.listToAttrs (
  builtins.concatMap (
    host:
    map (name: {
      name = "hosts/${host}/secrets/${name}.age";
      value.publicKeys = users ++ [ keys.hosts.${host} ];
    }) perHost.${host}
  ) (builtins.attrNames perHost)
)
