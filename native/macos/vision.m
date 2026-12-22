#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <ImageIO/ImageIO.h>

// One image per invocation keeps Vision allocations and failures isolated.
static int recognize(NSURL *url) {
    CGImageSourceRef source = CGImageSourceCreateWithURL((__bridge CFURLRef)url, NULL);
    if (!source) return 1;
    NSDictionary *options = @{
        (NSString *)kCGImageSourceCreateThumbnailFromImageAlways: @YES,
        (NSString *)kCGImageSourceCreateThumbnailWithTransform: @YES,
        (NSString *)kCGImageSourceThumbnailMaxPixelSize: @8192,
    };
    CGImageRef image = CGImageSourceCreateThumbnailAtIndex(source, 0, (__bridge CFDictionaryRef)options);
    CFRelease(source);
    if (!image) return 1;
    double width = CGImageGetWidth(image), height = CGImageGetHeight(image);
    VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:image options:@{}];
    CGImageRelease(image);
    VNRecognizeTextRequest *request = [VNRecognizeTextRequest new];
    request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
    request.automaticallyDetectsLanguage = YES;
    NSArray *supported = [request supportedRecognitionLanguagesAndReturnError:nil];
    NSMutableArray *languages = [NSMutableArray array];
    // Japanese must precede Chinese for Vision to retain kana in mixed CJK text.
    for (NSString *lang in @[@"ja-JP", @"en-US", @"zh-Hans", @"zh-Hant"]) {
        if ([supported containsObject:lang]) [languages addObject:lang];
    }
    if (languages.count) request.recognitionLanguages = languages;
    if (![handler performRequests:@[request] error:nil]) return 1;
    NSMutableArray *regions = [NSMutableArray array];
    for (VNRecognizedTextObservation *observation in request.results) {
        VNRecognizedText *line = [observation topCandidates:1].firstObject;
        if (!line.string.length) continue;
        CGRect box = observation.boundingBox;
        NSNumber *left = @(width * CGRectGetMinX(box)), *right = @(width * CGRectGetMaxX(box));
        NSNumber *top = @(height * (1 - CGRectGetMaxY(box))), *bottom = @(height * (1 - CGRectGetMinY(box)));
        [regions addObject:@{@"text": line.string, @"polygon": @[
            @[left, top], @[right, top], @[right, bottom], @[left, bottom]
        ]}];
    }
    NSData *data = [NSJSONSerialization dataWithJSONObject:@{@"regions": regions, @"width": @(width), @"height": @(height)} options:0 error:nil];
    if (!data) return 1;
    [[NSFileHandle fileHandleWithStandardOutput] writeData:data];
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 2) return 2;
        return recognize([NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]]);
    }
}
