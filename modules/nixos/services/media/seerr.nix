{ config, lib, pkgs, mkProxyHost, ... }:

let
  configDir = config.services.seerr.configDir;

  # Patch seerr to allow users to include their own userId in the POST body
  # without MANAGE_USERS/MANAGE_REQUESTS. The JellyfinEnhanced plugin uses
  # X-Api-User impersonation and echoes userId in the body; without this,
  # impersonated users (who lack manage permissions) get a spurious 403.
  patchedSeerr = pkgs.seerr.overrideAttrs (old: {
    patches = (old.patches or []) ++ [ ./patches/seerr-allow-self-userid.patch ];
  });

  # Ensure trustProxy is on before every start. Without it Express ignores
  # X-Forwarded-Proto from nginx and treats itself as plain HTTP, which breaks
  # the Secure flag on CSRF and session cookies and causes "api key rotated or
  # csrf protection enabled" errors from clients.
  configureProxy = pkgs.writeShellScript "seerr-configure-proxy" ''
    settings="${configDir}/settings.json"
    [ -f "$settings" ] || exit 0
    tmp=$(mktemp "$settings.XXXXXX")
    ${pkgs.jq}/bin/jq '.network.trustProxy = true' "$settings" > "$tmp" && {
      chown --reference="$settings" "$tmp"
      chmod --reference="$settings" "$tmp"
      mv "$tmp" "$settings"
    } || rm -f "$tmp"
  '';
in
{
  services.seerr = {
    enable = true;
    openFirewall = false;
    package = patchedSeerr;
  };

  # Run with + (root) so it can write to the DynamicUser-owned state dir.
  systemd.services.seerr.serviceConfig.ExecStartPre = [ "+${configureProxy}" ];

  services.nginx.virtualHosts."seerr.shimme.rs" = mkProxyHost {
    port = 5055;
    locationExtraConfig = "proxy_set_header X-Forwarded-Proto https;";
  };
}
