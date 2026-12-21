# A coding-agent CLI at one exact version. Build args: HARNESS (codex or claude-code) and
# VERSION. The build fails unless the installed CLI reports VERSION.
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

FROM node:22-bookworm-slim
ARG HARNESS
ARG VERSION
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pytest git curl ca-certificates jq ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1001 agent \
    && useradd --uid 1001 --gid 1001 --create-home --home-dir /home/agent agent \
    && git config --system user.name "Eval Agent" \
    && git config --system user.email "eval@example.invalid"
RUN case "$HARNESS" in \
        codex) npm install -g "@openai/codex@${VERSION}" ;; \
        claude-code) ;; \
        kimi) npm install -g "@moonshot-ai/kimi-code@${VERSION}" ;; \
        pi) npm install -g "@earendil-works/pi-coding-agent@${VERSION}" "pi-subagents@0.89.1" ;; \
        agy) \
            [ "$VERSION" = "1.5.13" ] || { echo "pinned agy sha512 matches 1.5.13 only, got $VERSION" >&2; exit 1; } ; \
            case "$(uname -m)" in \
                aarch64) \
                    url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.13-5999302598852608/linux-arm/cli_linux_arm64.tar.gz" ; \
                    sha="dccea2eb455099f5175f0c87cc47b38fcefe4cb0cb44dea3927469bb4bbf68ac3c0b30fc04affb24c17e90959386a93c3785e8e4b8b1a3338ca4e4d57b80057b" ;; \
                x86_64) \
                    url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.13-5999302598852608/linux-x64/cli_linux_x64.tar.gz" ; \
                    sha="014b37387703acab1f47cd532c8bb60167a6a3537b0f9891de03f1b1ffa9614307bc83c4b2f7551273b0877d722716b0cd9e26782f6b2a50705db4f05e18c68f" ;; \
                *) echo "unsupported arch: $(uname -m)" >&2; exit 1 ;; \
            esac ; \
            curl -fsSL "$url" -o /tmp/agy.tar.gz ; \
            echo "${sha}  /tmp/agy.tar.gz" | sha512sum -c - ; \
            tar -xzf /tmp/agy.tar.gz -C /tmp ; \
            install -m 755 /tmp/antigravity /usr/local/bin/antigravity ; \
            ln -sf /usr/local/bin/antigravity /usr/local/bin/agy ; \
            rm -f /tmp/agy.tar.gz /tmp/antigravity ;; \
        *) echo "unknown HARNESS: $HARNESS" >&2; exit 1 ;; \
    esac
USER agent
WORKDIR /home/agent
ENV PATH="/home/agent/.local/bin:${PATH}"
RUN if [ "$HARNESS" = claude-code ]; then \
        curl -fsSL https://downloads.claude.ai/claude-code-releases/bootstrap.sh \
            | bash -s -- "${VERSION}"; \
    fi
RUN case "$HARNESS" in \
        codex) installed="$(codex --version)" ;; \
        claude-code) installed="$(claude --version)" ;; \
        kimi) installed="$(kimi --version)" ;; \
        pi) test -d /usr/local/lib/node_modules/pi-subagents && installed="$(pi --version)" ;; \
        agy) installed="$(agy --version)" ;; \
    esac \
    && echo "installed: $installed" \
    && case "$installed" in \
        *"${VERSION}"*) ;; \
        *) echo "expected version ${VERSION}" >&2; exit 1 ;; \
    esac

COPY --from=go-toolchain /usr/local/go /usr/local/go
COPY --from=go-toolchain /opt/goproxy /opt/goproxy
ENV PATH="/usr/local/go/bin:/home/agent/.local/bin:${PATH}" \
    GOTOOLCHAIN="local" \
    GOPROXY="file:///opt/goproxy,off" \
    GOSUMDB="off"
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
