ARG GO_IMAGE=golang:1.25.12-bookworm@sha256:ea341baa9bd5ba6784f6d7161ace70544349a6242d54d34a0fbfd2c4d51c9d58
FROM ${GO_IMAGE} AS go-toolchain

RUN mkdir -p /tmp/seed /opt/goproxy \
    && printf 'module seed\n\ngo 1.25\n' > /tmp/seed/go.mod \
    && printf 'package main\n\nimport (\n\t_ "github.com/spf13/cobra"\n\t_ "github.com/spf13/cobra/doc"\n)\n\nfunc main() {}\n' > /tmp/seed/main.go \
    && cd /tmp/seed \
    && go get github.com/spf13/cobra@v1.10.2 \
    && go mod tidy \
    && go mod download -modcacherw all \
    && go list -m -mod=mod all \
    && cp -a "$(go env GOMODCACHE)/cache/download/." /opt/goproxy/ \
    && find /opt/goproxy -type d -name '@v' | while IFS= read -r vdir; do \
        : > "$vdir/list.tmp"; \
        for z in "$vdir"/*.zip; do \
            [ -f "$z" ] || continue; \
            ver="${z##*/}"; \
            ver="${ver%.zip}"; \
            if [ -f "$vdir/$ver.info" ] && [ -f "$vdir/$ver.mod" ]; then \
                printf '%s\n' "$ver" >> "$vdir/list.tmp"; \
            fi; \
        done; \
        sort -u "$vdir/list.tmp" > "$vdir/list"; \
        rm -f "$vdir/list.tmp"; \
        rm -f "$(dirname "$vdir")/@latest"; \
    done \
    && chmod -R a+rX /opt/goproxy \
    && rm -rf /tmp/seed

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1001 agent \
    && useradd --uid 1001 --gid 1001 --create-home --home-dir /home/agent agent
COPY --from=go-toolchain /usr/local/go /usr/local/go
COPY --from=go-toolchain /opt/goproxy /opt/goproxy
ENV PATH="/usr/local/go/bin:/home/agent/.local/bin:${PATH}" \
    GOTOOLCHAIN="local" \
    GOPROXY="file:///opt/goproxy,off" \
    GOSUMDB="off"
USER 1001:1001
WORKDIR /tmp
RUN set -e \
    && HOME=/tmp GOCACHE=/tmp/gocache GOPATH=/tmp/gopath sh -c ' \
        mkdir -p /tmp/verify1 /tmp/verify2 && \
        cd /tmp/verify1 && go mod init verify1 && go get github.com/spf13/cobra@latest && \
        printf "package main\nimport (_ \"github.com/spf13/cobra\"; _ \"github.com/spf13/cobra/doc\")\nfunc main() {}\n" > main.go && \
        go mod tidy && go build -o /tmp/v1 . && \
        cd /tmp/verify2 && go mod init verify2 && go get github.com/spf13/cobra@v1.10.2 && \
        printf "package main\nimport _ \"github.com/spf13/cobra\"\nfunc main() {}\n" > main.go && \
        go mod tidy && go build -o /tmp/v2 .' \
    && chmod -R u+w /tmp/gopath \
    && rm -rf /tmp/verify1 /tmp/verify2 /tmp/v1 /tmp/v2 /tmp/gocache /tmp/gopath
