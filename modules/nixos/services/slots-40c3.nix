{ config, mkProxyHost, ... }:

# The 40C3 copy of slots (the gambling repo's 40c3 branch): accounts of its
# own with a name and a password, as congress players have none in kanidm.
# Its own database, port and service; slots.nix is untouched.
# A forgotten password: sudo slots-40c3 reset-password <name>.
{
  # The word on the posters at the venue, asked for when making an account.
  age.secrets.slots-40c3-signup-code.file = ../../../hosts/shimmers/secrets/slots-40c3-signup-code.age;

  services.slots-40c3 = {
    enable = true;
    domain = "40c3.slots.shimme.rs";
    # 3085 is slots, 3086 d3nav.
    listenAddr = "127.0.0.1:3087";
    siteName = "Slots at 40C3";
    # Read via LoadCredential (as root).
    signupCodeFile = config.age.secrets.slots-40c3-signup-code.path;
    environment = {
      # As on slots.shimme.rs: from 10x the live feed has something to show.
      SLOTS_FEED_MIN_X = "10";
    };
  };

  services.nginx.virtualHosts."40c3.slots.shimme.rs" = mkProxyHost {
    port = 3087;
    websockets = false;
  };
}
