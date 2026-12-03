#include <jni.h>

extern char *rh_tailcat_call(char *request);
extern void rh_tailcat_free(char *response);

JNIEXPORT jstring JNICALL Java_studio_audiobook_reader_Tailcat_invoke(
        JNIEnv *env, jclass type, jstring request) {
    (void) type;
    const char *input = (*env)->GetStringUTFChars(env, request, 0);
    if (!input) return 0;
    char *output = rh_tailcat_call((char *) input);
    (*env)->ReleaseStringUTFChars(env, request, input);
    if (!output) return 0;
    jstring result = (*env)->NewStringUTF(env, output);
    rh_tailcat_free(output);
    return result;
}
