{ config, ... }:

{
  # Shared group key: whoever has it can see and post positions. The link to
  # hand out is https://d3nav.shimme.rs/#<key>.
  age.secrets.d3nav-key.file = ../../../hosts/shimmers/secrets/d3nav-key.age;

  # Sets up its own nginx virtual host.
  services.d3nav = {
    enable = true;
    domain = "d3nav.shimme.rs";
    groupKeyFile = config.age.secrets.d3nav-key.path;
  };
}
