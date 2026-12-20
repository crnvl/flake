# Fruit Fly TV: the flyceleste fly playing Celeste as a 24/7 Jellyfin Live
# TV channel, with the game's sound.
#
# A complete larval fruit-fly brain (the connectome trained in ~/flyceleste
# by flyceleste-train) plays the real game here: Celeste + Everest + the
# FlyCeleste mod run on a virtual X display (:77, 1280x720) with their sound
# on a PulseAudio null sink; the fly's brain server plays the game from the
# very start through every room the trainer already trains on, in order, and
# then starts over (rooms it has not learned send it back to the start), so
# the run grows with training until it is the whole game, start to finish.
# The brain is hot-reloaded as training goes.
# scripts/tv_server.py serves the M3U, an XMLTV guide that says how far the
# fly gets, the logo/banner and the live H.264/AAC MPEG-TS on 127.0.0.1:8745;
# ffmpeg only runs while someone watches.  The tuner and the guide are added
# to Jellyfin's Live TV config automatically (before Jellyfin starts).
#
# Celeste (Steam build) needs a logged-in Steam client.  Steam runs on the
# same display; log in ONCE (it remembers the login):
#   ssh -L 5977:127.0.0.1:5977 shimme.rs
#   sudo systemctl start flyceleste-tv-vnc      # VNC on localhost only
#   connect a VNC viewer to 127.0.0.1:5977, sign in to Steam ("remember me")
#   sudo systemctl stop flyceleste-tv-vnc
# Steam allows one running game per account: while the channel plays,
# starting a game elsewhere offers to take over (the channel's game then
# restarts once you are done).
{ config, lib, pkgs, ... }:

let
  dir = "/home/aleph/flyceleste";
  display = ":77";
  pulse = "/run/flyceleste-tv/pulse.sock";
  listen = "127.0.0.1:8745";

  python = pkgs.python3.withPackages (ps: with ps; [ numpy scipy pillow ]);

  env = {
    DISPLAY = display;
    PULSE_SERVER = "unix:${pulse}";
    HOME = "/home/aleph";
  };

  common = {
    User = "aleph";
    Group = "users";
    Restart = "always";
    RestartSec = "15s";
    Nice = 5;
  };

  # Jellyfin Live TV: add the M3U tuner and the XMLTV guide once.
  livetv = "/var/lib/jellyfin/config/livetv.xml";
  xml = "${pkgs.xmlstarlet}/bin/xmlstarlet";
  registerTv = pkgs.writeShellScript "jellyfin-flyceleste-tv" ''
    set -eu
    [ -e ${livetv} ] || exit 0
    # drop entries of ours that point elsewhere (an earlier port)
    ${xml} ed -L \
      -d "//TunerHostInfo[Id='8f1e2a0b5c3d4e6f9a7b0c1d2e3f4a5b' and Url!='http://${listen}/flyceleste.m3u']" \
      -d "//ListingsProviderInfo[Id='3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f' and Path!='http://${listen}/epg.xml']" \
      ${livetv}
    if ! ${xml} sel -t -v "count(//TunerHostInfo[Url='http://${listen}/flyceleste.m3u'])" ${livetv} | grep -qx 1; then
      ${xml} ed -L \
        -s "/LiveTvOptions/TunerHosts" -t elem -n TunerHostInfo -v "" \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Id -v 8f1e2a0b5c3d4e6f9a7b0c1d2e3f4a5b \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Url -v "http://${listen}/flyceleste.m3u" \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n Type -v m3u \
        -s "/LiveTvOptions/TunerHosts/TunerHostInfo[last()]" -t elem -n FriendlyName -v "Fruit Fly TV" \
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
        -s "/LiveTvOptions/ListingProviders/ListingsProviderInfo[last()]" -t elem -n Id -v 3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f \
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
  programs.steam.enable = true;

  systemd.services = {
    flyceleste-tv-display = {
      description = "Fruit Fly TV: virtual display";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = common // {
        ExecStart = "${pkgs.xorg.xorgserver}/bin/Xvfb ${display} -screen 0 1280x720x24 -nolisten tcp";
      };
    };

    flyceleste-tv-audio = {
      description = "Fruit Fly TV: game sound sink";
      wantedBy = [ "multi-user.target" ];
      environment.HOME = "/home/aleph";
      serviceConfig = common // {
        RuntimeDirectory = "flyceleste-tv";
        ExecStart = lib.concatStringsSep " " [
          "${pkgs.pulseaudio}/bin/pulseaudio --daemonize=no --exit-idle-time=-1 --disallow-exit"
          "--disable-shm -n"
          "-L 'module-native-protocol-unix socket=${pulse} auth-anonymous=1'"
          "-L 'module-null-sink sink_name=flytv sink_properties=device.description=FruitFlyTV'"
          "-L module-always-sink"
        ];
      };
    };

    flyceleste-tv-steam = {
      description = "Fruit Fly TV: Steam (Celeste needs a running client)";
      wantedBy = [ "multi-user.target" ];
      after = [ "flyceleste-tv-display.service" "flyceleste-tv-audio.service" "network-online.target" ];
      requires = [ "flyceleste-tv-display.service" "flyceleste-tv-audio.service" ];
      wants = [ "network-online.target" ];
      environment = env // { XDG_RUNTIME_DIR = "/run/flyceleste-tv-steam"; };
      serviceConfig = common // {
        RuntimeDirectory = "flyceleste-tv-steam";
        # the Steam runtime needs a D-Bus session bus
        ExecStart = "${pkgs.dbus}/bin/dbus-run-session --dbus-daemon=${pkgs.dbus}/bin/dbus-daemon -- ${config.programs.steam.package}/bin/steam -silent";
        RestartSec = "60s";
      };
    };

    flyceleste-tv-brain = {
      description = "Fruit Fly TV: the fly's brain (learned route from the start, on repeat)";
      wantedBy = [ "multi-user.target" ];
      path = [ pkgs.gcc ];
      environment = { PYTHONPATH = dir; OMP_NUM_THREADS = "1"; };
      serviceConfig = common // {
        WorkingDirectory = dir;
        ExecStart = "${python}/bin/python -u -m flyceleste.server --brain runs/fly/brain.json --live runs/tv/brain_live.json --port 6917 --mode route --temperature 0.2";
      };
    };

    flyceleste-tv-game = {
      description = "Fruit Fly TV: Celeste played by the fly";
      wantedBy = [ "multi-user.target" ];
      after = [ "flyceleste-tv-steam.service" "flyceleste-tv-brain.service" ];
      requires = [ "flyceleste-tv-display.service" "flyceleste-tv-audio.service" ];
      environment = env // {
        EVEREST_SAVEPATH = "${dir}/tv/saves";
        SDL_AUDIODRIVER = "pulse";
      };
      serviceConfig = common // {
        WorkingDirectory = "${dir}/game";
        ExecStartPre = "${pkgs.coreutils}/bin/sleep 20";   # let Steam come up
        ExecStart = "${pkgs.steam-run}/bin/steam-run ./Celeste";
        RestartSec = "30s";
      };
    };

    flyceleste-tv-http = {
      description = "Fruit Fly TV: M3U, guide and live stream for Jellyfin";
      wantedBy = [ "multi-user.target" ];
      environment = env;
      serviceConfig = common // {
        WorkingDirectory = dir;
        ExecStart = "${python}/bin/python -u ${dir}/scripts/tv_server.py --root ${dir} --listen ${listen} --display ${display} --sink flytv --ffmpeg ${pkgs.ffmpeg-full}/bin/ffmpeg";
      };
    };

    # started by hand for the one-time Steam login (see the top of this file)
    flyceleste-tv-vnc = {
      description = "Fruit Fly TV: VNC on localhost:5977 for the Steam login";
      after = [ "flyceleste-tv-display.service" ];
      serviceConfig = common // {
        Restart = "no";
        ExecStart = "${pkgs.x11vnc}/bin/x11vnc -display ${display} -localhost -rfbport 5977 -forever -shared -nopw";
      };
    };

    jellyfin.serviceConfig.ExecStartPre = lib.mkAfter [ "${registerTv}" ];
  };
}
