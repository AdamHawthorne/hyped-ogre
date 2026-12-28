FROM golang:1.27.3 AS build
RUN apt-get update && apt-get install -y protobuf-compiler make && go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.10
WORKDIR /src
RUN git clone --depth 1 --branch v1.0.161 https://github.com/wowsims/forever.git . && test "$(git rev-parse HEAD)" = c366002d4624a30a65e382428f613c72f3e62857
RUN make sim/core/proto/api.pb.go
COPY main.go ./cmd/ogre/main.go
RUN CGO_ENABLED=0 go build -tags=with_db -o /engine ./cmd/ogre
FROM python:3.13-slim
COPY --from=build /engine /engine
COPY server.py /server.py
USER 65534
ENV GOMAXPROCS=1 GOMEMLIMIT=700MiB
CMD ["python","/server.py"]
