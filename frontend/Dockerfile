FROM swaggerapi/swagger-ui:v5.31.0 AS swagger

FROM nginx:1.28-alpine
COPY default.conf /etc/nginx/conf.d/default.conf
COPY index.html openapi.yaml /usr/share/nginx/html/
COPY --from=swagger /usr/share/nginx/html/swagger-ui.css /usr/share/nginx/html/swagger-ui-bundle.js /usr/share/nginx/html/docs/
COPY docs.html /usr/share/nginx/html/docs/index.html
