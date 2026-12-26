{ config, ... }:

{
  imports = [
    ./disk-config.nix

    ../../modules/nixos/php.nix
    ../../modules/nixos/boxes/chroma.nix

    ../../modules/nixos/services/nginx.nix
    ../../modules/nixos/services/kanidm.nix
    ../../modules/nixos/services/monitoring
    ../../modules/nixos/services/flyceleste-train.nix
    ../../modules/nixos/services/jellyfin.nix
    ../../modules/nixos/services/navidrome.nix
    ../../modules/nixos/services/books.nix

    ../../modules/nixos/services/transmission.nix
    ../../modules/nixos/services/qbittorrent.nix

    ../../modules/nixos/services/vpn.nix
    ../../modules/nixos/services/monero.nix
    ../../modules/nixos/services/vaultwarden.nix
    ../../modules/nixos/services/nextcloud.nix
    ../../modules/nixos/services/mail.nix

    ../../modules/nixos/services/media/sabnzbd.nix
    ../../modules/nixos/services/media/prowlarr.nix
    ../../modules/nixos/services/media/sonarr.nix
    ../../modules/nixos/services/media/radarr.nix
    ../../modules/nixos/services/media/bazarr.nix
    ../../modules/nixos/services/media/lidarr.nix
    ../../modules/nixos/services/media/slskd.nix
    ../../modules/nixos/services/media/aurral.nix
    ../../modules/nixos/services/media/seerr.nix
    ../../modules/nixos/services/media/seerr-usage.nix
    ../../modules/nixos/services/media/janitor.nix
    ../../modules/nixos/services/media/byparr.nix
    ../../modules/nixos/services/media/recyclarr.nix
    ../../modules/nixos/services/media/tunarr.nix
    ../../modules/nixos/services/media/decluttarr.nix
    ../../modules/nixos/services/media/haiku-tv.nix
    ../../modules/nixos/services/media/flyceleste-tv.nix
    ../../modules/nixos/services/media/rtsp-grid-tv.nix
    # Webcam -> Jellyfin Live TV; disabled for now, re-enable together with
    # hosts/corridors/webcam.nix.
    # ../../modules/nixos/services/media/webcam-livetv.nix

    ../../modules/nixos/services/catshift.nix
    ../../modules/nixos/services/exo.nix
    ../../modules/nixos/services/proxyagain.nix
    ../../modules/nixos/services/katzentempel.nix
    ../../modules/nixos/services/infer.nix
    ../../modules/nixos/services/slots.nix
    ../../modules/nixos/services/slots-40c3.nix
    ../../modules/nixos/services/d3nav.nix
    ../../modules/nixos/services/fdroid.nix
  ];

  system.stateVersion = "26.05";

  # Headroom for memory-heavy services: idle pages can move out instead of
  # the OOM killer stepping in.
  swapDevices = [
    {
      device = "/var/lib/swapfile";
      size = 16 * 1024;
    }
  ];

  my.mediaJanitor.dryRun = false;
  networking = {
    hostName = "shimmers";
    hosts = {
      "127.0.0.1" = [
        "id.shimme.rs"
        "jellyfin.shimme.rs"
      ];
    };
  };

  # Read-only deploy key so `nixos-rebuild` can fetch the private proxyagain
  # flake input over SSH. Only usable for that one repo.
  #
  # This is scoped to a dedicated "git-gay-proxyagain" host alias (matching
  # the flake input's URL in flake.nix), rather than "git.gay" itself, so it
  # only ever applies to that one fetch. A blanket "Host git.gay" override
  # would hijack every other SSH connection to git.gay too - including this
  # flake repo's own `git pull` - and this deploy key isn't authorized for
  # any of those.
  #
  # Bootstrapping note: agenix only decrypts secrets to /run/agenix during
  # system activation, which happens *after* the flake has already been
  # evaluated (and its inputs fetched). So the very first switch that
  # introduces this secret needs it pre-placed manually - see the flake repo
  # notes for the one-time bootstrap command. Every switch after that (and
  # every reboot) is handled automatically by agenix.
  #
  # Owner is "aleph", not "root": `nixos-rebuild switch` invoked via plain
  # `sudo` builds/evaluates as the original calling user (only the final
  # activation runs as root), so the key must be readable by aleph. It cannot
  # simply be group-readable (root:wheel 0440), because OpenSSH refuses any
  # private key with group/other permission bits ("UNPROTECTED PRIVATE KEY
  # FILE") - the fetch then fails whenever the input isn't in the nix store
  # yet. A 0400 key owned by aleph passes ssh's check for both aleph and root
  # (root can read it regardless). This adds no real exposure since aleph
  # already has unrestricted root via sudo anyway.
  age.secrets.proxyagain-deploy-key = {
    file = ./secrets/proxyagain-deploy-key.age;
    owner = "aleph";
    group = "users";
    mode = "0400";
  };

  # Same arrangement for the private unuo flake input (haiku-tv), with its
  # own read-only deploy key and host alias. It needs the same one-time
  # bootstrap as proxyagain the first time it is introduced.
  age.secrets.unuo-deploy-key = {
    file = ./secrets/unuo-deploy-key.age;
    owner = "aleph";
    group = "users";
    mode = "0400";
  };

  # Same arrangement for the private infer flake input, with the same one-time
  # bootstrap the first time it is introduced.
  age.secrets.infer-deploy-key = {
    file = ./secrets/infer-deploy-key.age;
    owner = "aleph";
    group = "users";
    mode = "0400";
  };

  # Same arrangement for the private slots flake input (the gambling repo),
  # with the same one-time bootstrap the first time it is introduced.
  age.secrets.slots-deploy-key = {
    file = ./secrets/slots-deploy-key.age;
    owner = "aleph";
    group = "users";
    mode = "0400";
  };

  programs.ssh.extraConfig = ''
    Host git-gay-proxyagain
      HostName git.gay
      User git
      IdentityFile ${config.age.secrets.proxyagain-deploy-key.path}
      IdentitiesOnly yes
      StrictHostKeyChecking accept-new

    Host git-gay-unuo
      HostName git.gay
      User git
      IdentityFile ${config.age.secrets.unuo-deploy-key.path}
      IdentitiesOnly yes
      StrictHostKeyChecking accept-new

    Host git-gay-infer
      HostName git.gay
      User git
      IdentityFile ${config.age.secrets.infer-deploy-key.path}
      IdentitiesOnly yes
      StrictHostKeyChecking accept-new

    Host git-gay-slots
      HostName git.gay
      User git
      IdentityFile ${config.age.secrets.slots-deploy-key.path}
      IdentitiesOnly yes
      StrictHostKeyChecking accept-new
  '';
}
