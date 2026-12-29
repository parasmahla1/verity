import { SignUp } from "@clerk/nextjs";

export default async function SignUpPage({
  searchParams,
}: {
  searchParams: Promise<{ redirect_url?: string }>;
}) {
  const invited = (await searchParams).redirect_url === "/invitations/accept";
  return (
    <SignUp
      path="/sign-up"
      routing="path"
      signInUrl="/sign-in"
      forceRedirectUrl={invited ? "/invitations/accept" : "/dashboard"}
      signInForceRedirectUrl={invited ? "/invitations/accept" : "/dashboard"}
    />
  );
}
