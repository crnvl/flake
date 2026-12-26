{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    nixpkgs-2311.url = "github:NixOS/nixpkgs/nixos-23.11";
    # aurral 3.1 for the patches in aurral.nix, which do not fit 3.4 yet.
    nixpkgs-aurral.url = "github:NixOS/nixpkgs/c555305170f8bdcc9d420912c04cdf3d6d61d08c";

    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    agenix = {
      url = "github:ryantm/agenix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    vpn-confinement.url = "github:Maroka-chan/VPN-Confinement";

    catshift = {
      url = "git+https://git.gay/67/catshift";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Deliberately not following our nixpkgs: exo pins its wasm-bindgen crate
    # to the exact wasm-bindgen-cli version in its own lock, and a different
    # nixpkgs would break its web build.
    exo.url = "git+https://git.gay/67/exo";

    proxyagain = {
      url = "git+ssh://git@git-gay-proxyagain/67/proxyagain";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Private like proxyagain: fetched with its own deploy key through the
    # "git-gay-unuo" host alias (see hosts/shimmers/default.nix).
    unuo = {
      url = "git+ssh://git@git-gay-unuo/67/unuo";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # Its dark-ambient branch, run as a second channel (same deploy key).
    unuo-dark = {
      url = "git+ssh://git@git-gay-unuo/67/unuo?ref=dark-ambient";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Private, with its own read-only deploy key through the "git-gay-infer"
    # host alias (see hosts/shimmers/default.nix).
    infer = {
      url = "git+ssh://git@git-gay-infer/67/infer";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Private, with its own read-only deploy key through the "git-gay-slots"
    # host alias (see hosts/shimmers/default.nix).
    slots = {
      url = "git+ssh://git@git-gay-slots/67/gambling";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # The same repo's 40c3 branch: the congress's own copy of slots, with
    # accounts of its own (40c3.slots.shimme.rs), beside the main one.
    slots-40c3 = {
      url = "git+ssh://git@git-gay-slots/67/gambling?ref=40c3";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Live group map for Congress (d3nav.shimme.rs).
    d3nav = {
      url = "git+https://git.gay/67/d3nav";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    niri.url = "github:sodiboo/niri-flake";

    lanzaboote = {
      url = "github:nix-community/lanzaboote/v1.2.0";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    helium = {
      url = "github:oxcl/nix-flake-helium-browser";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      home-manager,
      ...
    }@inputs:
    let
      # user host helper
      mkHost =
        hostname:
        nixpkgs.lib.nixosSystem {
          specialArgs = { inherit self inputs; };
          modules = [
            ./hosts/${hostname}
            ./modules/nixos/common.nix
            ./modules/nixos/desktop.nix
            ./modules/nixos/dev.nix
            ./modules/nixos/zsh.nix

            inputs.niri.nixosModules.niri
            inputs.disko.nixosModules.disko
            inputs.agenix.nixosModules.default
            home-manager.nixosModules.home-manager
            {
              home-manager = {
                useGlobalPkgs = true;
                useUserPackages = true;
                backupFileExtension = ".bak";
                users.aleph = import ./hosts/${hostname}/users/aleph.nix;
                extraSpecialArgs = { inherit self inputs; };
              };
            }
          ];
        };

      # server host helper
      mkServer =
        hostname:
        nixpkgs.lib.nixosSystem {
          specialArgs = { inherit self inputs; };
          modules = [
            inputs.disko.nixosModules.disko
            inputs.agenix.nixosModules.default
            inputs.vpn-confinement.nixosModules.default
            inputs.catshift.nixosModules.default
            inputs.exo.nixosModules.default
            inputs.proxyagain.nixosModules.default
            inputs.unuo.nixosModules.default
            inputs.unuo-dark.nixosModules.dark
            inputs.infer.nixosModules.default
            inputs.slots.nixosModules.default
            inputs.slots-40c3.nixosModules.congress
            inputs.d3nav.nixosModules.default
            ./hosts/${hostname}
            ./modules/nixos/common.nix
            ./modules/nixos/server.nix
            ./modules/nixos/zsh.nix
          ];
        };
    in
    {
      nixosConfigurations = {
        chambers = mkHost "chambers";
        corridors = mkHost "corridors";
        shimmers = mkServer "shimmers";
      };
    };
}
