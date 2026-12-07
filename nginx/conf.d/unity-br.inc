# Unity WebGL build files are precompressed with Brotli (*.br, EditorBuild) or gzip (*.gz, ViewerBuild). The browser
# unpacks them itself when the response says Content-Encoding and has the type of the file inside.
# Included in the locations that serve the build; not a .conf file, so nginx doesn't load it on its own.

location ~ \.wasm\.br$ {
    types { }
    default_type application/wasm;
    gzip off;
    add_header Content-Encoding br;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}

location ~ \.js\.br$ {
    types { }
    default_type application/javascript;
    gzip off;
    add_header Content-Encoding br;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}

location ~ \.br$ {
    types { }
    default_type application/octet-stream;
    gzip off;
    add_header Content-Encoding br;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}

# gzip off: without these, .gz files are application/octet-stream, which gzip_types compresses a second time
location ~ \.wasm\.gz$ {
    types { }
    default_type application/wasm;
    gzip off;
    add_header Content-Encoding gzip;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}

location ~ \.js\.gz$ {
    types { }
    default_type application/javascript;
    gzip off;
    add_header Content-Encoding gzip;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}

location ~ \.(data|symbols\.json)\.gz$ {
    types { }
    default_type application/octet-stream;
    gzip off;
    add_header Content-Encoding gzip;
    add_header Vary Accept-Encoding;
    add_header Cache-Control "no-cache" always;
}
