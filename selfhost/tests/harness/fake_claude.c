/* Synthetic Claude Code CLI for goal_auto_resume_e2e.py only.
 *
 * The first invocation in a lane reports a recognizable usage-limit error;
 * later invocations succeed and echo the session id they were resumed with.
 * This exercises the real runner's quota classification, session retention
 * and same-session resume without any model call or real quota use.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    const char *model = "synthetic-goal-model";
    const char *session = NULL;
    int resume = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--model") && i + 1 < argc) {
            model = argv[++i];
        } else if (!strcmp(argv[i], "--session-id") && i + 1 < argc) {
            session = argv[++i];
            resume = 0;
        } else if (!strcmp(argv[i], "--resume") && i + 1 < argc) {
            session = argv[++i];
            resume = 1;
        }
    }
    char sink[4096];
    while (fread(sink, 1, sizeof sink, stdin) > 0) {
    }
    const char *home = getenv("HOME");
    if (!home || !session) {
        return 2;
    }
    char count_path[4096], log_path[4096];
    snprintf(count_path, sizeof count_path, "%s/fake-count", home);
    snprintf(log_path, sizeof log_path, "%s/fake-calls.log", home);
    int call = 0;
    FILE *file = fopen(count_path, "r");
    if (file) {
        if (fscanf(file, "%d", &call) != 1) {
            call = 0;
        }
        fclose(file);
    }
    call++;
    file = fopen(count_path, "w");
    if (!file) {
        return 3;
    }
    fprintf(file, "%d\n", call);
    fclose(file);
    file = fopen(log_path, "a");
    if (file) {
        fprintf(file, "call=%d mode=%s session=%s\n", call,
                resume ? "resume" : "session-id", session);
        fclose(file);
    }
    if (call == 1) {
        printf("{\"is_error\":true,\"result\":\"Claude usage limit reached "
               "(synthetic fault)\",\"session_id\":\"%s\"}\n", session);
    } else {
        printf("{\"is_error\":false,\"session_id\":\"%s\",\"modelUsage\":"
               "{\"%s\":{\"input_tokens\":1,\"output_tokens\":1}},"
               "\"result\":\"{\\\"text\\\": \\\"DONE synthetic resume\\\", "
               "\\\"mentions\\\": []}\"}\n", session, model);
    }
    return 0;
}
