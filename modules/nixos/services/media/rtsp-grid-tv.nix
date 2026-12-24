# RTSP Grid TV: verified public RTSP streams as a Jellyfin Live TV channel.
#
# scripts/rtsp_grid_tv.py serves an M3U channel, an XMLTV guide and a live
# H.264 MPEG-TS on 127.0.0.1:8746. The picture is four RTSP streams in a 2x2
# grid, taken from rtsp_playable_streams.csv (output of the opr project's
# update_rtsp_findings.py). Every slot-seconds the grid advances to the next
# group of four, wrapping around the list. ffmpeg only runs while someone is
# watching.
#
# The list is refreshed once an hour: rtsp-grid-tv-refresh runs the vendored
# update_rtsp_findings.py to export Opr's RTSP endpoints over SSH, probe new
# ones, and merge them into the state CSVs and probed-device snapshot. It then
# re-verifies every available stream and atomically replaces the verified and
# playable CSVs; the server re-reads the playable CSV on the next slot without
# a restart. The checked-in CSVs and snapshot seed the state directory on first
# start.
#
# The tuner and the XMLTV guide are registered in Jellyfin's Live TV config
# automatically before Jellyfin starts.
{ config, lib, pkgs, ... }:

let
  listen = "127.0.0.1:8746";
  slotSeconds = 60;
  stateDir = "/var/lib/rtsp-grid-tv";
  here = ./rtsp-grid-tv;

  # Keep the Python helpers together in one store directory: the updater
  # looks up probe_rtsp_streams.py and verify_rtsp_playback.py next to itself.
  scripts = pkgs.runCommand "rtsp-grid-tv-scripts" { } ''
    mkdir -p $out
    cp ${here + "/rtsp_grid_tv.py"} $out/rtsp_grid_tv.py
    cp ${here + "/update_rtsp_findings.py"} $out/update_rtsp_findings.py
    cp ${here + "/probe_rtsp_streams.py"} $out/probe_rtsp_streams.py
    cp ${here + "/verify_rtsp_playback.py"} $out/verify_rtsp_playback.py
    cp ${here + "/play_rtsp_in_vlc.py"} $out/play_rtsp_in_vlc.py
    chmod +x $out/*.py
  '';

  server = "${scripts}/rtsp_grid_tv.py";
  updater = "${scripts}/update_rtsp_findings.py";
  verifier = "${scripts}/verify_rtsp_playback.py";
  seedAvailable = here + "/rtsp_available_streams.csv";
  seedVerified = here + "/rtsp_streams_verified.csv";
  seedPlayable = here + "/rtsp_playable_streams.csv";
  seedSnapshot = here + "/rtsp_devices.json";
  labelFont = "${pkgs.dejavu_fonts}/share/fonts/truetype/DejaVuSans-Bold.ttf";

  seedScript = pkgs.writeShellScript "rtsp-grid-tv-seed" ''
    set -eu
    state=${stateDir}
    umask 077
    ${pkgs.coreutils}/bin/mkdir -p "$state" "$state/scratch" "$state/.ssh"
    ${pkgs.coreutils}/bin/chmod 0700 "$state/.ssh"
    if [ ! -e "$state/rtsp_available_streams.csv" ]; then
      ${pkgs.coreutils}/bin/install -m 0644 ${seedAvailable} "$state/rtsp_available_streams.csv"
    fi
    if [ ! -e "$state/rtsp_streams_verified.csv" ]; then
      ${pkgs.coreutils}/bin/install -m 0644 ${seedVerified} "$state/rtsp_streams_verified.csv"
    fi
    if [ ! -e "$state/rtsp_playable_streams.csv" ]; then
      ${pkgs.coreutils}/bin/install -m 0644 ${seedPlayable} "$state/rtsp_playable_streams.csv"
    fi
    if [ ! -e "$state/scratch/rtsp_devices.json" ]; then
      ${pkgs.coreutils}/bin/install -m 0644 ${seedSnapshot} "$state/scratch/rtsp_devices.json"
    fi
    # Dedicated key and SSH config for exporting Opr's database and probing on
    # 5-htp.store. The matching public key is authorized there out of band.
    if [ ! -e "$state/.ssh/id_ed25519" ]; then
      ${pkgs.openssh}/bin/ssh-keygen -q -t ed25519 -N "" \
        -C "rtsp-tv@shimmers" -f "$state/.ssh/id_ed25519"
    fi
    ${pkgs.coreutils}/bin/printf '%s\n' \
      'Host 5-htp.store' \
      "  IdentityFile $state/.ssh/id_ed25519" \
      '  IdentitiesOnly yes' \
      '  StrictHostKeyChecking accept-new' \
      "  UserKnownHostsFile $state/.ssh/known_hosts" \
      > "$state/.ssh/config"
    ${pkgs.coreutils}/bin/chmod 0600 "$state/.ssh/config"
  '';

  refreshScript = pkgs.writeShellScript "rtsp-grid-tv-refresh" ''
    set -u
    state=${stateDir}
    cd "$state" || exit 1

    # Discover endpoints new to Opr and merge their probe/verify results into
    # the state CSVs and snapshot. Keep going to re-verify the existing list
    # even if the DB export or remote probe fails.
    update_rc=0
    ${pkgs.python3}/bin/python3 -u ${updater} \
      --probe-concurrency 256 --verify-concurrency 6 \
      --udp-client-range 7777-7827 || update_rc=$?

    tmp=$(${pkgs.coreutils}/bin/mktemp -d "$state/.refresh.XXXXXX") || exit 1
    trap '${pkgs.coreutils}/bin/rm -rf "$tmp"' EXIT
    verify_rc=0
    ${pkgs.python3}/bin/python3 -u ${verifier} \
      "$state/rtsp_available_streams.csv" \
      -o "$tmp/rtsp_streams_verified.csv" \
      --playable-output "$tmp/rtsp_playable_streams.csv" \
      --concurrency 6 || verify_rc=$?
    # Keep the previous list if verification failed or every stream died
    # (e.g. a network outage).
    if [ "$verify_rc" -eq 0 ] \
      && [ -e "$tmp/rtsp_playable_streams.csv" ] \
      && [ "$(${pkgs.coreutils}/bin/wc -l < "$tmp/rtsp_playable_streams.csv")" -gt 1 ]; then
      ${pkgs.coreutils}/bin/chmod 0644 "$tmp/rtsp_streams_verified.csv" "$tmp/rtsp_playable_streams.csv"
      ${pkgs.coreutils}/bin/mv -f "$tmp/rtsp_streams_verified.csv" "$state/rtsp_streams_verified.csv"
      ${pkgs.coreutils}/bin/mv -f "$tmp/rtsp_playable_streams.csv" "$state/rtsp_playable_streams.csv"
    else
      echo "rtsp-grid-tv-refresh: verification produced no playable streams; keeping existing list" >&2
      verify_rc=1
    fi

    if [ "$update_rc" -ne 0 ]; then
      exit "$update_rc"
    fi
    exit "$verify_rc"
  '';

  livetv = "/var/lib/jellyfin/config/livetv.xml";
  xml = "${pkgs.xmlstarlet}/bin/xmlstarlet";
  registerTv = pkgs.writeShellScript "jellyfin-rtsp-grid-tv" ''
    set -eu
    [ -e ${livetv} ] || exit 0
    # drop entries of ours that point elsewhere (an earlier port)
    ${xml} ed -L \
      -d "//TunerHostInfo[Id='6b1c9f4a2d3e4f5a8b7c9d0e1f2a3b4c' and Url!='http://${listen}/rtsp-grid.m3u']" \
      -d "//ListingsProviderInfo[Id='4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a' and Path!='http://${listen}/epg.xml']" \
      ${livetv}
    if ! ${xml} sel -t -v "count(//TunerHostInfo[Url='http://${listen}/rtsp-grid.m3u'])" ${livetv} | grep -qx 1; then
      ${xml} ed -L \
        -s "/LiveTvOptions/TunerHosts" -t elem -n TunerHostInfo -v "" \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Id -v 6b1c9f4a2d3e4f5a8b7c9d0e1f2a3b4c \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Url -v "http://${listen}/rtsp-grid.m3u" \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Type -v m3u \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n FriendlyName -v "RTSP Grid" \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n ImportFavoritesOnly -v false \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n AllowHWTranscoding -v false \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n AllowFmp4TranscodingContainer -v false \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n AllowStreamSharing -v true \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n FallbackMaxStreamingBitrate -v 30000000 \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n EnableStreamLooping -v false \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n TunerCount -v 0 \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n IgnoreDts -v true \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n ReadAtNativeFramerate -v false \
        ${livetv}
    fi
    if ! ${xml} sel -t -v "count(//ListingsProviderInfo[Path='http://${listen}/epg.xml'])" ${livetv} | grep -qx 1; then
      ${xml} ed -L \
        -s "/LiveTvOptions/ListingProviders" -t elem -n ListingsProviderInfo -v "" \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n Id -v 4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n Type -v xmltv \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n Path -v "http://${listen}/epg.xml" \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n EnabledTuners -v "" \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n EnableAllTuners -v true \
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n ChannelMappings -v "" \
        ${livetv}
    fi
  '';
in
{
  users.users.rtsp-tv = {
    isSystemUser = true;
    group = "rtsp-tv";
    # OpenSSH resolves ~/.ssh from the passwd home directory, not $HOME.
    home = stateDir;
  };
  users.groups.rtsp-tv = { };

  systemd.services.rtsp-grid-tv = {
    description = "RTSP Grid TV: 2x2 public RTSP streams for Jellyfin Live TV";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      User = "rtsp-tv";
      Group = "rtsp-tv";
      StateDirectory = "rtsp-grid-tv";
      ExecStartPre = seedScript;
      ExecStart = "${pkgs.python3}/bin/python3 -u ${server} --csv ${stateDir}/rtsp_playable_streams.csv --listen ${listen} --slot-seconds ${toString slotSeconds} --ffmpeg ${pkgs.ffmpeg-full}/bin/ffmpeg --font ${labelFont}";
      Restart = "on-failure";
      RestartSec = "5s";
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectSystem = "strict";
      ProtectHome = true;
    };
  };

  systemd.services.rtsp-grid-tv-refresh = {
    description = "RTSP Grid TV: update RTSP findings and re-verify playable streams";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    path = [ pkgs.python3 pkgs.openssh pkgs.coreutils ];
    environment.HOME = stateDir;
    serviceConfig = {
      Type = "oneshot";
      User = "rtsp-tv";
      Group = "rtsp-tv";
      StateDirectory = "rtsp-grid-tv";
      WorkingDirectory = stateDir;
      ExecStartPre = seedScript;
      ExecStart = refreshScript;
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      Nice = 10;
    };
  };

  systemd.timers.rtsp-grid-tv-refresh = {
    description = "RTSP Grid TV: update RTSP findings and re-verify streams hourly";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      Unit = "rtsp-grid-tv-refresh.service";
      OnBootSec = "2min";
      OnCalendar = "hourly";
      RandomizedDelaySec = "2min";
      Persistent = true;
    };
  };

  systemd.services.jellyfin.serviceConfig.ExecStartPre = lib.mkAfter [ "${registerTv}" ];
}
