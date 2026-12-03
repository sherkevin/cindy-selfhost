/* Synthetic native CLI for the S03 executor-control acceptance only.
 *
 * Reads the prompt, optionally sleeps so a pause or interjection can arrive
 * while the turn is running, and returns a Claude-shaped structured reply.
 * It never calls a model or a provider.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    const char *model = "synthetic-control";
    const char *session = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--model") && i + 1 < argc) {
            model = argv[++i];
        } else if (!strcmp(argv[i], "--session-id") && i + 1 < argc) {
            session = argv[++i];
        } else if (!strcmp(argv[i], "--resume") && i + 1 < argc) {
            session = argv[++i];
        }
    }
    char prompt[65536];
    size_t used = 0, got;
    while (used < sizeof prompt - 1 &&
           (got = fread(prompt + used, 1, sizeof prompt - 1 - used, stdin)) > 0) {
        used += got;
    }
    prompt[used] = 0;
    const char *home = getenv("HOME");
    char count_path[4096], log_path[4096];
    snprintf(count_path, sizeof count_path, "%s/control-count", home ? home : "/tmp");
    snprintf(log_path, sizeof log_path, "%s/control-calls.log", home ? home : "/tmp");
    int call = 0;
    FILE *file = fopen(count_path, "r");
    if (file) {
        if (fscanf(file, "%d", &call) != 1) call = 0;
        fclose(file);
    }
    call++;
    file = fopen(count_path, "w");
    if (file) {
        fprintf(file, "%d\n", call);
        fclose(file);
    }
    int interjection = strstr(prompt, "OPERATOR_INTERJECTION") != NULL;
    file = fopen(log_path, "a");
    if (file) {
        fprintf(file, "call=%d interjection=%d session=%s\n", call, interjection,
                session ? session : "");
        fclose(file);
    }
#ifndef SLEEP_SECONDS
#define SLEEP_SECONDS 2
#endif
#ifndef FAKE_MENTION
#define FAKE_MENTION "[]"
#endif
    sleep(SLEEP_SECONDS);
    if (!session) session = "00000000-0000-4000-8000-000000000000";
    const char *text = interjection ? "EXEC_OUTPUT INTERJECTION_SEEN" : "EXEC_OUTPUT BASE";
    const char *mentions = getenv("FAKE_MENTIONS");
    if (!mentions) mentions = "[]";
    printf("{\"is_error\":false,\"session_id\":\"%s\",\"modelUsage\":"
           "{\"%s\":{\"input_tokens\":1,\"output_tokens\":1}},"
           "\"result\":\"{\\\"text\\\": \\\"%s\\\", \\\"mentions\\\": " FAKE_MENTION "}\"}\n",
           session, model, text);
    return 0;
}
