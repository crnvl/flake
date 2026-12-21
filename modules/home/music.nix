{ pkgs, ... }:

let
  wine = pkgs.wineWow64Packages.stagingFull;

  # Pinned to an exact build: Image-Line's flstudio_win_installer redirect
  # always points at the newest one. To update, take the version from where
  # https://support.image-line.com/redirect/flstudio_win_installer redirects
  # and refresh the hash with `nix store prefetch-file <url>`.
  version = "26.2.3.5893";

  installer = pkgs.fetchurl {
    name = "flstudio_win64_${version}.exe";
    url = "https://install.image-line.com/flstudio/flstudio_win64_${version}.exe";
    hash = "sha256-61KmNOF62p2YL1sPICSU4bEnArgRoYarUOHkN2HQYvo=";
  };

  # Starts FL Studio from its own Wine prefix. The first run creates the
  # prefix and installs the pinned version silently; after a version bump
  # the next run installs the new one over the old.
  fl-studio = pkgs.writeShellApplication {
    name = "fl-studio";
    runtimeInputs = [
      wine
      pkgs.coreutils
      pkgs.findutils
    ];
    text = ''
      export WINEPREFIX="''${XDG_DATA_HOME:-$HOME/.local/share}/wineprefixes/fl-studio"
      export WINEARCH=win64
      export WINEFSYNC=1
      export WINEDEBUG="''${WINEDEBUG:--all}"
      # Wine's own launcher and link-handler entries call a bare `wine`,
      # which is not on PATH; the entries below replace them.
      export WINEDLLOVERRIDES="winemenubuilder.exe=d"

      # The installer registers itself for uninstalling with its version.
      installed() {
        grep -qF '"DisplayVersion"="${version}"' "$WINEPREFIX/system.reg" 2>/dev/null
      }

      find_fl() {
        find "$WINEPREFIX/drive_c/Program Files/Image-Line" -maxdepth 2 -iname 'FL64.exe' 2>/dev/null | sort | tail -n 1
      }

      if [ ! -d "$WINEPREFIX/drive_c" ]; then
        echo ">> creating Wine prefix at $WINEPREFIX"
        mkdir -p "$WINEPREFIX"
        wineboot --init
        wineserver -w
      fi

      if ! installed; then
        echo ">> installing FL Studio ${version}"
        # The installer exits with 199 even after a good install, so the
        # registry is checked instead of its exit code.
        wine ${installer} /S || true
        wineserver -w

        if ! installed || [ -z "$(find_fl)" ]; then
          echo "FL Studio ${version} is not installed after running the installer" >&2
          exit 1
        fi
      fi

      fl="$(find_fl)"

      # Project files from a file manager come in as Unix paths.
      args=()
      for arg in "$@"; do
        if [ -e "$arg" ]; then
          args+=("$(winepath -w "$arg")")
        else
          args+=("$arg")
        fi
      done

      exec wine "$fl" "''${args[@]}"
    '';
  };
in

{
  home.packages = [ fl-studio ];

  xdg.desktopEntries = {
    fl-studio = {
      name = "FL Studio";
      genericName = "Digital Audio Workstation";
      exec = "fl-studio %f";
      terminal = false;
      categories = [
        "AudioVideo"
        "Audio"
      ];
    };

    # Unlocking with an Image-Line account logs in through the browser,
    # which then hands the result back as a flstudio:// link. FL64.exe
    # passes the link on to the FL Studio that is already running.
    fl-studio-url = {
      name = "FL Studio (link handler)";
      exec = "fl-studio %u";
      terminal = false;
      noDisplay = true;
      mimeType = [ "x-scheme-handler/flstudio" ];
    };
  };

  xdg.mimeApps.defaultApplications."x-scheme-handler/flstudio" = "fl-studio-url.desktop";
}
