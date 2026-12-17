# codeintel-graph-indexer-go: scip-go built with a pinned Go toolchain
# (go.mod: go 1.27.0, toolchain go1.27.3), so go/types understands the module.
FROM golang:1.27.3-alpine3.24@sha256:d200d2dd76b03a99b52651fd1325aff7dcd35422c35c01bac56571b0507f3deb
ENV GOTOOLCHAIN=local CGO_ENABLED=0
RUN go install github.com/scip-code/scip-go/cmd/scip-go@v0.2.9 \
 && mv /go/bin/scip-go /usr/local/bin/scip-go && scip-go --version
