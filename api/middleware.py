from django.http.request import RawPostDataException


class ChunkedBodyContentLengthMiddleware:
    """
    Buffer the request body and populate META['CONTENT_LENGTH'] when a
    body-bearing request (POST, PUT, PATCH) arrives with a missing, empty, or
    zero CONTENT_LENGTH (e.g., Transfer-Encoding: chunked behind a proxy).
    """

    BODY_METHODS = {'POST', 'PUT', 'PATCH'}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in self.BODY_METHODS:
            raw_cl = request.META.get('CONTENT_LENGTH')
            try:
                content_length = int(raw_cl) if raw_cl not in (None, '') else 0
            except (ValueError, TypeError):
                request.META.pop('CONTENT_LENGTH', None)
                content_length = 0

            if content_length <= 0:
                try:
                    body = request.body
                except RawPostDataException:
                    body = None

                if body:
                    request.META['CONTENT_LENGTH'] = str(len(body))

        return self.get_response(request)
