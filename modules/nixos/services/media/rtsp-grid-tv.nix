# RTSP Grid TV: verified public RTSP streams as a Jellyfin Live TV channel.
#
# scripts/rtsp_grid_tv.py serves an M3U channel, an XMLTV guide and a live
# H.264 MPEG-TS on 127.0.0.1:8746. The picture is four RTSP streams in a 2x2
# grid, taken from rtsp_playable_streams.csv (output of the opr project's
# verify_rtsp_playback.py). Every slot-seconds the grid advances to the next
# group of four, wrapping around the list. ffmpeg only runs while someone is
# watching.
#
# The list is refreshed once an hour: rtsp-grid-tv-refresh runs
# verify_rtsp_playback.py over the available streams CSV and atomically
# replaces the playable CSV in /var/lib/rtsp-grid-tv; the server re-reads it on
# the next slot without a restart. The checked-in playable CSV seeds the state
# directory on first start.
#
# The tuner and the XMLTV guide are registered in Jellyfin's Live TV config
# automatically before Jellyfin starts.
{ config, lib, pkgs, ... }:

let
  listen = "127.0.0.1:8746";
  slotSeconds = 60;
  stateDir = "/var/lib/rtsp-grid-tv";
  here = ./rtsp-grid-tv;

  server = here + "/rtsp_grid_tv.py";
  verifier = here + "/verify_rtsp_playback.py";
  availableCsv = here + "/rtsp_available_streams.csv";
  seedPlayable = here + "/rtsp_playable_streams.csv";
  labelFont = "${pkgs.dejavu_fonts}/share/fonts/truetype/DejaVuSans-Bold.ttf";

  seedScript = pkgs.writeShellScript "rtsp-grid-tv-seed" ''
    set -eu
    state=${stateDir}
    ${pkgs.coreutils}/bin/mkdir -p "$state"
    if [ ! -e "$state/rtsp_playable_streams.csv" ]; then
      ${pkgs.coreutils}/bin/install -m 0644 ${seedPlayable} "$state/rtsp_playable_streams.csv"
    fi
  '';

  refreshScript = pkgs.writeShellScript "rtsp-grid-tv-refresh" ''
    set -eu
    state=${stateDir}
    tmp=$(${pkgs.coreutils}/bin/mktemp -d "$state/.refresh.XXXXXX")
    trap '${pkgs.coreutils}/bin/rm -rf "$tmp"' EXIT
    ${pkgs.python3}/bin/python3 ${verifier} ${availableCsv} \
      -o "$tmp/rtsp_streams_verified.csv" \
      --playable-output "$tmp/rtsp_playable_streams.csv" \
      --concurrency 8
    # Keep the previous list if every stream failed (e.g. a network outage).
    if [ "$(${pkgs.coreutils}/bin/wc -l < "$tmp/rtsp_playable_streams.csv")" -gt 1 ]; then
      ${pkgs.coreutils}/bin/chmod 0644 "$tmp/rtsp_streams_verified.csv" "$tmp/rtsp_playable_streams.csv"
      ${pkgs.coreutils}/bin/mv -f "$tmp/rtsp_streams_verified.csv" "$state/rtsp_streams_verified.csv"
      ${pkgs.coreutils}/bin/mv -f "$tmp/rtsp_playable_streams.csv" "$state/rtsp_playable_streams.csv"
    else
      echo "rtsp-grid-tv-refresh: no playable streams verified; keeping existing list" >&2
      exit 1
    fi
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
    description = "RTSP Grid TV: re-verify available RTSP streams";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      User = "rtsp-tv";
      Group = "rtsp-tv";
      StateDirectory = "rtsp-grid-tv";
      ExecStart = refreshScript;
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      Nice = 10;
    };
  };

  systemd.timers.rtsp-grid-tv-refresh = {
    description = "RTSP Grid TV: refresh playable RTSP streams hourly";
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
