#!/bin/sh
# 轻松刷题桌面入口 CGI
# 桌面用 /cgi/ThirdParty/shuati/index.cgi/ 打开时，把请求原样转发到本机 18099，
# 这样飞牛桌面无论走 HTTP 还是 HTTPS，都是同源访问，不会出现 iframe 空白或混合内容拦截。

TARGET_HOST=127.0.0.1
TARGET_PORT=18099
TARGET_SCHEME=http

# 兼容从应用数据目录读取实际端口（可选）
if [ -n "${TRIM_PKGVAR:-}" ] && [ -r "${TRIM_PKGVAR}/runtime-ports.env" ]; then
    . "${TRIM_PKGVAR}/runtime-ports.env"
fi
if [ -n "${BACKEND_PORT:-}" ]; then TARGET_PORT="$BACKEND_PORT"; fi

REQ_URI=${REQUEST_URI:-""}
URI_NO_QUERY="${REQ_URI%%\?*}"
QUERY_STRING=${QUERY_STRING:-""}

# 结尾没有斜杠时补一个，页面里的 style.css / app.js 相对路径才能正确解析
case "$URI_NO_QUERY" in
    */index.cgi)
        if [ -n "$QUERY_STRING" ]; then
            LOCATION="${URI_NO_QUERY}/?${QUERY_STRING}"
        else
            LOCATION="${URI_NO_QUERY}/"
        fi
        printf "Status: 302 Found\r\n"
        printf "Location: %s\r\n" "$LOCATION"
        printf "Content-Type: text/plain; charset=utf-8\r\n"
        printf "Cache-Control: no-store\r\n\r\n"
        printf "Redirecting\n"
        exit 0
        ;;
esac

case "$URI_NO_QUERY" in
    *index.cgi*) REL_PATH="${URI_NO_QUERY#*index.cgi}" ;;
    *)           REL_PATH="$URI_NO_QUERY" ;;
esac
[ -z "$REL_PATH" ] && REL_PATH="/"

case "$REL_PATH" in
    *..*)
        printf "Status: 400 Bad Request\r\n"
        printf "Content-Type: text/plain; charset=utf-8\r\n\r\n"
        printf "Bad Request\n"
        exit 1
        ;;
esac

CURL=$(command -v curl 2>/dev/null)
if [ -z "$CURL" ]; then
    printf "Status: 500 Internal Server Error\r\n"
    printf "Content-Type: text/plain; charset=utf-8\r\n\r\n"
    printf "系统缺少 curl，无法连接轻松刷题后端。请重新安装应用或联系维护者。\n"
    exit 0
fi

TARGET_URL="${TARGET_SCHEME}://${TARGET_HOST}:${TARGET_PORT}${REL_PATH}"
if [ -n "$QUERY_STRING" ]; then
    TARGET_URL="${TARGET_URL}?${QUERY_STRING}"
fi

set -- -sS --connect-timeout 3 --max-time 300
[ -n "${HTTP_ACCEPT:-}" ]          && set -- "$@" -H "accept: ${HTTP_ACCEPT}"
[ -n "${HTTP_ACCEPT_LANGUAGE:-}" ] && set -- "$@" -H "accept-language: ${HTTP_ACCEPT_LANGUAGE}"
[ -n "${HTTP_USER_AGENT:-}" ]      && set -- "$@" -H "user-agent: ${HTTP_USER_AGENT}"
[ -n "${HTTP_COOKIE:-}" ]          && set -- "$@" -H "cookie: ${HTTP_COOKIE}"
[ -n "${HTTP_REFERER:-}" ]         && set -- "$@" -H "referer: ${HTTP_REFERER}"
# 仅由本机 CGI 注入真实来源 IP，后端只信任本机传来的 XFF，直连 18099 无法伪造。
[ -n "${REMOTE_ADDR:-}" ]          && set -- "$@" -H "x-forwarded-for: ${REMOTE_ADDR}"
if [ "${HTTPS:-}" = "on" ] || [ -n "${HTTP_X_FORWARDED_PROTO:-}" ]; then
    set -- "$@" -H "x-forwarded-proto: ${HTTP_X_FORWARDED_PROTO:-https}"
fi

METHOD=${REQUEST_METHOD:-GET}
set -- "$@" -X "$METHOD"
case "$METHOD" in
    POST|PUT|PATCH|DELETE)
        set -- "$@" -H "Content-Type: ${CONTENT_TYPE:-application/json}"
        set -- "$@" --data-binary @-
        ;;
esac

HEADER_FILE=$(mktemp)
BODY_FILE=$(mktemp)
trap 'rm -f "$HEADER_FILE" "$BODY_FILE"' EXIT

STATUS_CODE=$("$CURL" "$@" -D "$HEADER_FILE" -o "$BODY_FILE" -w '%{http_code}' "$TARGET_URL" 2>/dev/null)
if [ -z "$STATUS_CODE" ] || [ "$STATUS_CODE" = "000" ]; then
    printf "Status: 502 Bad Gateway\r\n"
    printf "Content-Type: text/html; charset=utf-8\r\n"
    printf "Cache-Control: no-store\r\n\r\n"
    printf '<!doctype html><meta charset="utf-8"><title>轻松刷题后端未启动</title><body style="font:15px/1.7 system-ui;padding:28px;color:#222"><h2>轻松刷题后端没有启动</h2><p>请到飞牛应用中心把「轻松刷题」停止，再点启动；如果仍打不开，查看应用数据目录里的 <code>shuati.log</code>。</p><p style="color:#777">错误：连不上本机 18099 端口。</p></body>\n'
    exit 0
fi

if [ "$STATUS_CODE" != "200" ]; then
    STATUS_TEXT=$(grep '^HTTP/' "$HEADER_FILE" | tail -1 | tr -d '\r' | cut -d' ' -f3-)
    printf "Status: %s %s\r\n" "$STATUS_CODE" "${STATUS_TEXT:-Error}"
fi

CT_LINE=$(grep -i '^content-type:' "$HEADER_FILE" | tail -1 | tr -d '\r')
CACHE_LINE=$(grep -i '^cache-control:' "$HEADER_FILE" | tail -1 | tr -d '\r')
CL_LINE=$(grep -i '^content-length:' "$HEADER_FILE" | tail -1 | tr -d '\r')
CD_LINE=$(grep -i '^content-disposition:' "$HEADER_FILE" | tail -1 | tr -d '\r')
SET_COOKIE_LINES=$(grep -i '^set-cookie:' "$HEADER_FILE" | tr -d '\r')

if [ -n "$CT_LINE" ]; then
    printf "%s\r\n" "$CT_LINE"
else
    case "$REL_PATH" in
        *.js)    printf "Content-Type: text/javascript; charset=utf-8\r\n" ;;
        *.css)   printf "Content-Type: text/css; charset=utf-8\r\n" ;;
        *.png)   printf "Content-Type: image/png\r\n" ;;
        *.svg)   printf "Content-Type: image/svg+xml\r\n" ;;
        *.html|/) printf "Content-Type: text/html; charset=utf-8\r\n" ;;
        *)       printf "Content-Type: application/octet-stream\r\n" ;;
    esac
fi

case "$REL_PATH" in
    /|/index.html|*.html)
        printf "Cache-Control: private, no-store, no-cache, max-age=0, must-revalidate\r\n"
        ;;
    *)
        if [ -n "$CACHE_LINE" ]; then printf "%s\r\n" "$CACHE_LINE"; fi
        ;;
esac

[ -n "$CD_LINE" ] && printf "%s\r\n" "$CD_LINE"
if [ -n "$SET_COOKIE_LINES" ]; then
    printf '%s\n' "$SET_COOKIE_LINES" | while IFS= read -r line; do
        printf "%s\r\n" "$line"
    done
fi
[ -n "$CL_LINE" ] && printf "%s\r\n" "$CL_LINE"
printf "\r\n"
cat "$BODY_FILE"
