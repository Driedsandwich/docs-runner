# Squid sends the check name and the fields required by that check.
{
    check = $1
    target = tolower($2)
    sni = tolower($3)
    host = tolower($4)
    valid = (NF == 4 && target ~ /^[a-z0-9.-]+$/)

    if (check == "git-upload-pack")
        valid = (NF == 2 && $2 ~ /^\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/git-upload-pack$/ &&
                 $2 !~ /\/(\.|\.\.)\//)
    else if (check == "sni")
        valid = valid && sni == target
    else if (check == "https")
        valid = valid && sni == target && (host == target || host == target ":443")
    else if (check == "http")
        valid = valid && (host == target || host == target ":80")
    else
        valid = 0

    print (valid ? "OK" : "ERR")
    fflush()
}
