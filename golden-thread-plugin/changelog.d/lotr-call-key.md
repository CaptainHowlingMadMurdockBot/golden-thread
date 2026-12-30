- **gt-lotr: a connection can require a call key (partly built; not usable yet).** `lotr connection set ID --call-key
  new|off` makes or removes it; LOTR keeps it as a `store:` secret and never prints it. The engine refuses every
  operation on such a connection without it (`call_key_required`), reads included, leaves its operations out of search
  and cuts its status row to local facts without probing it. Not built yet: the socket, HTTP and client side that would
  carry the key, and the farm broker presenting it, so for now **a connection with a call key refuses every caller**.
  The requirement is not signed: whoever can edit `registry.json` can remove it, and a shell session of the same user
  can read the stored key. `off` asks a person; `new` asks nobody.
